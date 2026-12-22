"""Role-aware storage boundary for user-selected workbooks and new outputs.

Runtime state, caches and scratch keep using security.local_path. Only an explicitly
selected source workbook or a new export may live on an authorized Windows SMB share.
"""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Iterable
from contextlib import contextmanager
import ctypes
from functools import wraps
from hashlib import sha256
import inspect
import os
from pathlib import Path
import stat
import tempfile
import time
from uuid import uuid4

from src.security import AuditError, local_path

_DRIVE_REMOTE = 4
_WNNC_NET_SMB = 0x00020000
_REPARSE_POINT = 0x400
# Offline, recall-on-open and recall-on-data-access mark content that is not present on the share.
_PLACEHOLDER = 0x1000 | 0x40000 | 0x400000
# Transparent server-side tags. They never redirect a client the way links and junctions do.
_SERVER_TAGS = frozenset({0x8000000A, 0x80000012, 0x80000013})  # DFS, DFSR, DEDUP
_BLOCKED_SHARES = frozenset({"pipe", "mailslot", "ipc$", "davwwwroot"})
_DISCONNECTED = frozenset({
    51, 53, 54, 55, 58, 59, 64, 67, 71, 121, 1167, 1203, 1222, 1225, 1231, 1232, 1236, 1256, 1311, 2250,
})
_DENIED = frozenset({5, 65, 1219, 1326, 1327, 1330, 1331, 1385, 1909})
_BLOCK = 1024 * 1024


def is_disconnected(exc: BaseException) -> bool:
    """True for an unreachable server or share. Python maps several of these to FileNotFoundError."""
    return getattr(exc, "winerror", None) in _DISCONNECTED


def io_code(exc: OSError, default: str) -> str:
    """Return the most specific diagnostic code that the operating system evidence supports."""
    winerror = getattr(exc, "winerror", None)
    if winerror in _DISCONNECTED:
        return "network_unavailable"
    if winerror in (32, 33):
        return "sharing_violation"
    if winerror in _DENIED or isinstance(exc, PermissionError):
        return "access_denied"
    return default


class SourceStats:
    """Counters for one network source. They never hold a path or workbook content."""

    def __init__(self) -> None:
        self.calls = self.bytes = self.digests = 0
        self.seconds = 0.0
        self.mode = "direct"
        self.stages: dict[str, float] = {}

    def add(self, size: int, started: float) -> None:
        self.calls += 1
        self.bytes += size
        self.seconds += time.monotonic() - started

    def snapshot(self) -> dict[str, object]:
        return {
            "source_mode": self.mode, "source_read_calls": self.calls, "source_read_bytes": self.bytes,
            "source_wait_s": round(self.seconds, 2), "source_digests": self.digests,
            "stage_s": {name: round(value, 2) for name, value in self.stages.items()},
        }


class SourceStream:
    """Seekable read-only view of one open network workbook.

    load() hashes the file in one sequential pass. When the RAM budget has room, that pass also
    keeps the compressed bytes, so later ZIP access reads exactly what was hashed. Otherwise, or
    after the buffer was reclaimed, reads go to the original handle in cached 256 KiB blocks.
    Callers serialize seek and read, as ZipFile does. Reclaiming is safe from any thread.
    """

    WINDOW = 256 * 1024
    SLOTS = 8  # two parts are decompressed in turn, plus the central directory

    def __init__(self, raw, size: int, resources, stats: SourceStats) -> None:
        self._raw = raw
        self._size = size
        self._resources = resources
        self._stats = stats
        self._blocks: OrderedDict[int, bytes] = OrderedDict()
        self._data: bytearray | None = None
        self._position = 0
        self._window = 0
        resources.adjust_usage("transport", self.WINDOW * self.SLOTS)
        self._window = self.WINDOW * self.SLOTS

    def load(self, check: Callable[[], None], progress: Callable[[int, int], None]) -> bytes:
        size = self._size
        data = None
        if size and self._resources.reserve_transport(size):
            try:
                data = bytearray(size)
            except MemoryError:
                self._resources.adjust_usage("transport", -size)
        checksum = sha256()
        done = 0
        try:
            # The scratch block fits the window reservation, which is still unused here.
            with memoryview(data if data is not None else bytearray(min(_BLOCK, size))) as view:
                self._raw.seek(0)
                while done < size:
                    check()
                    amount = min(_BLOCK, size - done)
                    start = done if data is not None else 0
                    with view[start:start + amount] as block:
                        began = time.monotonic()
                        count = self._raw.readinto(block)
                        self._stats.add(count or 0, began)
                        if not count:
                            raise AuditError("source_changed", 2)
                        checksum.update(block[:count])
                    done += count
                    progress(done, size)
        except BaseException:
            if data is not None:
                self._resources.adjust_usage("transport", -size)
            raise
        self._stats.digests += 1
        if data is not None:
            self._data = data
            self._stats.mode = "memory"
            self._resources.add_reclaimer(self.release_backing)
        return checksum.digest()

    def release_backing(self) -> int:
        """Drop the retained compressed bytes once. Later reads use the original handle."""
        with self._resources.lock:
            data, self._data = self._data, None
            if data is None:
                return 0
            self._stats.mode = "released"
            self._resources.remove_reclaimer(self.release_backing)
            self._resources.adjust_usage("transport", -len(data))
            return len(data)

    def close(self) -> None:
        self.release_backing()
        self._blocks.clear()
        with self._resources.lock:
            window, self._window = self._window, 0
            if window:
                self._resources.adjust_usage("transport", -window)

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._position

    def seek(self, offset: int, whence: int = 0) -> int:
        position = offset + (0, self._position, self._size)[whence]
        if position < 0:
            raise ValueError("negative seek position")
        self._position = position
        return position

    def read(self, amount: int | None = -1) -> bytes:
        start = min(self._position, self._size)
        end = self._size if amount is None or amount < 0 else min(self._size, start + amount)
        self._position = max(self._position, end)
        data = self._data
        if data is not None:
            with memoryview(data) as view:
                return bytes(view[start:end])
        parts = []
        while start < end:
            index = start // self.WINDOW
            block = self._block(index)
            part = block[start - index * self.WINDOW:end - index * self.WINDOW]
            parts.append(part)
            start += len(part)
        return b"".join(parts)

    def _block(self, index: int) -> bytes:
        block = self._blocks.get(index)
        if block is not None:
            self._blocks.move_to_end(index)
            return block
        if len(self._blocks) >= self.SLOTS:
            self._blocks.popitem(last=False)
        start = index * self.WINDOW
        block = b""
        wanted = min(self.WINDOW, self._size - start)
        self._raw.seek(start)
        while len(block) < wanted:
            began = time.monotonic()
            more = self._raw.read(wanted - len(block))
            self._stats.add(len(more or b""), began)
            if not more:
                raise AuditError("source_changed", 2)
            block += more
        self._blocks[index] = block
        return block


def _plain(path: Path) -> str:
    """Remove an extended-length prefix from a drive or UNC path. Device paths keep theirs."""
    text = str(path).replace("/", "\\")
    if text[:8].upper() == "\\\\?\\UNC\\":
        return "\\\\" + text[8:]
    if text.startswith("\\\\?\\") and text[5:6] == ":":
        return text[4:]
    return text


def _on_remote_drive(text: str) -> bool:
    anchor = Path(text).absolute().anchor
    return anchor.startswith("\\\\") or ctypes.windll.kernel32.GetDriveTypeW(anchor) == _DRIVE_REMOTE


def is_network(path: Path) -> bool:
    """Recognize UNC and remote-drive paths without contacting the server."""
    if os.name != "nt":
        return False
    text = _plain(path)
    if text.startswith(("\\\\?\\", "\\\\.\\")):
        return False
    if text.startswith("\\\\"):
        return True
    return _on_remote_drive(text)


class _RemoteProtocol(ctypes.Structure):
    """FILE_REMOTE_PROTOCOL_INFO from WinBase.h."""

    _fields_ = [
        ("version", ctypes.c_ushort), ("size", ctypes.c_ushort), ("protocol", ctypes.c_uint32),
        ("major", ctypes.c_ushort), ("minor", ctypes.c_ushort), ("revision", ctypes.c_ushort),
        ("reserved", ctypes.c_ushort), ("flags", ctypes.c_uint32),
        ("generic", ctypes.c_uint32 * 8), ("specific", ctypes.c_uint32 * 16),
    ]


def _open_handle(path: Path, access: int, flags: int):
    """Open an existing item read-only with full sharing. Raises OSError with the Windows code."""
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateFileW(str(path), access, 7, None, 3, flags, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return kernel, handle


def explain(exc: OSError, path: Path) -> OSError:
    """Recover the Windows cause. Python's open and read report only a generic errno."""
    if os.name != "nt" or getattr(exc, "winerror", None) is not None:
        return exc
    try:
        kernel, handle = _open_handle(path, 0x80000000, 0)  # GENERIC_READ
    except OSError as cause:
        return cause
    kernel.CloseHandle(handle)
    return exc


def _remote_protocol(path: Path) -> int | None:
    """Ask Windows which redirector serves an open handle. None means it reported no remote protocol."""
    from ctypes import wintypes

    # FILE_READ_ATTRIBUTES with FILE_FLAG_BACKUP_SEMANTICS also opens folders
    kernel, handle = _open_handle(path, 0x80, 0x02000000)
    kernel.GetFileInformationByHandleEx.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
    ]
    try:
        info = _RemoteProtocol()
        if kernel.GetFileInformationByHandleEx(handle, 13, ctypes.byref(info), ctypes.sizeof(info)):
            return info.protocol
        error = ctypes.get_last_error()
        if error in _DISCONNECTED:
            raise ctypes.WinError(error)
        return None
    finally:
        kernel.CloseHandle(handle)


def _check_names(path: Path) -> None:
    text = _plain(path)
    if text.startswith("\\\\"):
        server, _, rest = text[2:].partition("\\")
        share, _, tail = rest.partition("\\")
        # WebDAV redirector names carry @SSL or @port after the server.
        if not server or not share or "@" in server or server in (".", "?") or share.casefold() in _BLOCKED_SHARES:
            raise AuditError("unsupported_storage", 2)
    else:
        tail = text[2:]
    if ":" in tail or "\x00" in text:
        raise AuditError("unsupported_storage", 2)


def _check_share(path: Path) -> None:
    absolute = path.absolute()
    _check_names(absolute)
    for item in (*reversed(absolute.parents), absolute):
        try:
            info = item.lstat()
        except FileNotFoundError as exc:
            if is_disconnected(exc):
                raise
            continue
        attributes = getattr(info, "st_file_attributes", 0)
        redirected = attributes & _REPARSE_POINT and getattr(info, "st_reparse_tag", 0) not in _SERVER_TAGS
        if stat.S_ISLNK(info.st_mode) or redirected or attributes & _PLACEHOLDER:
            raise AuditError("restricted_storage_reparse", 2)
    for item in (absolute, *absolute.parents):
        try:
            protocol = _remote_protocol(item)
        except FileNotFoundError as exc:
            if is_disconnected(exc):
                raise
            continue
        if protocol != _WNNC_NET_SMB:
            raise AuditError("unsupported_storage", 2)
        return
    raise AuditError("network_unavailable", 2)


def authorized_path(path: Path) -> Path:
    """Accept an eligible local path or SMB path for a user-selected source or output.

    OSError is left to the caller so that denied, missing and disconnected stay distinct.
    """
    if is_network(path):
        _check_share(path)
        return path
    return local_path(path)


def _universal(path: Path) -> str | None:
    """Return the UNC identity of a remote path, or None when Windows cannot supply it."""
    text = _plain(path.absolute())
    if not text.startswith("\\\\"):
        size = ctypes.c_uint32(65536)
        buffer = ctypes.create_string_buffer(size.value)
        if ctypes.windll.mpr.WNetGetUniversalNameW(text, 1, buffer, ctypes.byref(size)):
            return None
        text = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_wchar_p))[0] or ""
    return os.path.normpath(text).casefold() if text else None


def may_alias(source: Path, destination: Path) -> bool:
    """Fail closed when a remote path might name the same file as the other path."""
    remote = is_network(source), is_network(destination)
    if not any(remote):
        return False
    if all(remote):
        names = _universal(source), _universal(destination)
        if None in names:
            return source.name.casefold() == destination.name.casefold()
        return names[0] == names[1]
    # A server may export a folder of this computer. File ids are not comparable across that boundary.
    try:
        other = destination.stat()
    except FileNotFoundError as exc:
        return is_disconnected(exc)
    except OSError:
        return True
    try:
        original = source.stat()
    except OSError:
        return True
    return (original.st_size, original.st_mtime_ns) == (other.st_size, other.st_mtime_ns)


@contextmanager
def local_scratch():
    """Temporary folder on strictly local storage for building a complete output before publication."""
    try:
        root = local_path(Path(tempfile.gettempdir()))
    except AuditError:
        raise AuditError("temp_storage", 5) from None
    with tempfile.TemporaryDirectory(dir=root, prefix=".excel-lens-") as folder:
        yield Path(folder)


def _checksum(path: Path) -> bytes:
    value = sha256()
    with path.open("rb") as stream:
        while block := stream.read(_BLOCK):
            value.update(block)
    return value.digest()


def _copy_new(local: Path, remote: Path, check: Callable[[], None] | None) -> bytes:
    """Create a new remote file, flush it and confirm the stored bytes."""
    value = sha256()
    with local.open("rb") as source, remote.open("xb") as target:
        while block := source.read(_BLOCK):
            if check:
                check()
            value.update(block)
            target.write(block)
        target.flush()
        os.fsync(target.fileno())
    if _checksum(remote) != value.digest():
        raise AuditError("output_uncertain", 5)
    return value.digest()


def _temporary(final: Path) -> Path:
    return final.with_name(f".excellens_stage_{uuid4().hex}.tmp")


def _withdraw(files: list[list]) -> bool:
    """Remove only this operation's files. False means that something could not be confirmed."""
    clean = True
    for temporary, final, checksum, attempted in files:
        try:
            temporary.unlink()
            continue
        except FileNotFoundError as exc:
            if is_disconnected(exc):
                clean = False
                continue
        except OSError:
            clean = False
            continue
        if not attempted:
            continue
        try:
            # The rename may have completed. Delete only content that this export wrote.
            if _checksum(final) == checksum:
                final.unlink()
            else:
                clean = False
        except OSError:
            clean = False
    return clean


def publish_new(
    files: Iterable[tuple[Path, Path]],
    check: Callable[[], None] | None = None,
    verify: Callable[[], None] | None = None,
) -> None:
    """Publish complete local files under new names on a share. Existing files are never replaced."""
    staged: list[list] = []
    try:
        for local, final in files:
            if os.path.lexists(final):
                raise AuditError("network_output_exists", 2)
            entry = [_temporary(final), final, None, False]
            staged.append(entry)
            entry[2] = _copy_new(local, entry[0], check)
        if check:
            check()
        if verify:
            verify()
        for entry in staged:
            temporary, final, _, _ = entry
            size = temporary.stat().st_size
            entry[3] = True
            try:
                os.rename(temporary, final)  # Windows refuses an existing name
            except FileExistsError:
                raise AuditError("network_output_exists", 2) from None
            if final.stat().st_size != size:
                raise AuditError("output_uncertain", 5)
    except BaseException as exc:
        if not _withdraw(staged):
            raise AuditError("output_uncertain", 5) from exc
        raise


def publish_tree(local: Path, final: Path, check: Callable[[], None] | None = None) -> Path:
    """Publish one complete local report folder as a new folder on a share."""
    items = sorted(local.rglob("*"))
    temporary = _temporary(final)
    created = False
    try:
        temporary.mkdir()
        created = True
        for item in items:
            target = temporary / item.relative_to(local)
            if item.is_dir():
                target.mkdir()
            else:
                _copy_new(item, target, check)
        try:
            os.rename(temporary, final)
        except FileExistsError:
            raise AuditError("network_output_exists", 2) from None
        for item in items:
            if item.is_file() and (final / item.relative_to(local)).stat().st_size != item.stat().st_size:
                raise AuditError("output_uncertain", 5)
    except BaseException as exc:
        if created:
            try:
                for item in reversed(items):
                    target = temporary / item.relative_to(local)
                    if item.is_file():
                        target.unlink(missing_ok=True)
                    elif target.exists():
                        target.rmdir()
                temporary.rmdir()
            except OSError:
                raise AuditError("output_uncertain", 5) from exc
        raise
    return final


def network_output(*, csv_folder: bool = False):
    """Let a local exporter also create new files on a share.

    A remote destination is built completely in local scratch by the unchanged exporter,
    then published without replacement. Local destinations take the original path.
    """
    def decorate(export):
        signature = inspect.signature(export)

        @wraps(export)
        def run(*args, **kwargs):
            bound = signature.bind(*args, **kwargs)
            values = bound.arguments
            destination = values["destination"]
            if not is_network(destination):
                return export(*args, **kwargs)
            from src.explorer.intelligence import check_source_unchanged

            overview = values.get("overview")
            event = values.get("cancel_event")
            folder = csv_folder and values["fmt"].lower() == "csv"
            authorized_path(destination)
            if overview is not None and may_alias(overview.source_path, destination):
                raise AuditError("output_collision", 2)
            if not folder and os.path.lexists(destination):
                raise AuditError("network_output_exists", 2)

            def check():
                if event is not None and event.is_set():
                    raise AuditError("cancelled", 130)

            def verify():
                if overview is not None:
                    check_source_unchanged(overview.source_path, overview)

            root = destination if folder else destination.parent
            with local_scratch() as scratch:
                values["destination"] = scratch if folder else scratch / destination.name
                values["allow_overwrite"] = False
                result = export(*bound.args, **bound.kwargs)
                root.mkdir(parents=True, exist_ok=True)
                publish_new(
                    [(item, root / item.name) for item in sorted(scratch.iterdir())], check, verify,
                )
            return _relocate(result, scratch, root)

        return run
    return decorate


def _relocate(result, scratch: Path, root: Path):
    def move(path: Path) -> Path:
        return root / path.relative_to(scratch)

    if isinstance(result, Path):
        return move(result)
    from dataclasses import replace
    return replace(
        result, output_path=move(result.output_path),
        companion_paths=tuple(move(path) for path in result.companion_paths),
    )
