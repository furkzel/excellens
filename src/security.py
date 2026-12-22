"""Bounded, read-only ZIP and defused XML access. Errors carry fixed codes."""
from contextlib import contextmanager
from hashlib import sha256
from pathlib import PurePosixPath
from stat import S_IFMT, S_IFREG, S_IFDIR
import os
from shutil import disk_usage
import re
import stat
import struct
from urllib.parse import unquote
from zipfile import ZipFile, ZIP_DEFLATED, ZIP_STORED
from xml.etree.ElementTree import Element, ParseError

try:
    from defusedxml.ElementTree import DefusedXMLParser
    from defusedxml.common import DefusedXmlException
except ImportError:
    DefusedXMLParser = None
    class DefusedXmlException(Exception):
        pass


class AuditError(Exception):
    def __init__(self, code, status=4, details=()):
        self.code = code
        self.status = status
        self.details = tuple(details)
        super().__init__(code)


def digest(stream, limit, check=None, progress=None):
    stream.seek(0)
    checksum = sha256()
    count = 0
    while block := stream.read(1024 * 1024):
        if check: check()
        count += len(block)
        if count > limit:
            raise AuditError("archive_limit")
        checksum.update(block)
        if progress: progress(count)
    stream.seek(0)
    return checksum.digest()


def local_path(path):
    if path.drive.startswith("\\\\") or str(path).startswith(("\\\\", "//")):
        raise AuditError("local_required", 2)
    if any(":" in part for part in path.parts[1 if path.anchor else 0:]):
        raise AuditError("local_required", 2)
    if os.name == "nt":
        from ctypes import windll
        if windll.kernel32.GetDriveTypeW(path.absolute().anchor) == 4:
            raise AuditError("local_required", 2)
    # Reject junctions and symlinks before following them. A mapped drive can
    # still be remote and must be checked by the workplace administrator.
    absolute = path.absolute()
    for item in (*reversed(absolute.parents), absolute):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if info.st_mode and stat.S_ISLNK(info.st_mode):
            raise AuditError("local_required", 2)
        # OneDrive may use ordinary paths and sync them out of process.
        if getattr(info, "st_file_attributes", 0) & 0x400:
            raise AuditError("local_required", 2)
    return path


def resource_headroom(output, profile):
    if profile != "large":
        return
    if disk_usage(output).free < 256 * 1024**2:
        raise AuditError("resource_headroom", 5)
    if os.name == "nt":
        import ctypes
        class Memory(ctypes.Structure):
            _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32)] + [
                (field, ctypes.c_uint64) for field in
                ("total", "available", "page_total", "page_available", "virtual_total",
                 "virtual_available", "extended")
            ]
        state = Memory()
        state.length = ctypes.sizeof(state)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(state)) and state.available < 512*1024**2:
            raise AuditError("resource_headroom", 5)


def validate_member(name):
    core = name.removesuffix("/")
    if (
        not core or len(core) > 512 or core.startswith("/")
        or any(ch in core for ch in '\\:%?#<>"|*')
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in core)
        or any(p in ("", ".", "..") or p.endswith((".", " ")) for p in core.split("/"))
    ):
        raise AuditError("zip_path")
    return core


def resolve_target(part, target):
    if len(target) > 1536 or re.search(r"%(?![0-9a-fA-F]{2})|%2f|%5c|%2e", target, re.I):
        raise AuditError("relationship_path")
    try:
        target = unquote(target, errors="strict")
    except UnicodeError:
        raise AuditError("relationship_path") from None
    if not target or target.startswith("//") or target.endswith("/"):
        raise AuditError("relationship_path")
    segments = [] if target.startswith("/") or "/" not in part else part.split("/")[:-1]
    for segment in target.removeprefix("/").split("/"):
        if segment == ".." and segments:
            segments.pop()
        elif segment in ("", ".", ".."):
            raise AuditError("relationship_path")
        else:
            segments.append(segment)
    return validate_member("/".join(segments))


def relationship_part(part):
    parent, _, name = part.rpartition("/")
    return f"{parent}/_rels/{name}.rels".lstrip("/")


def central_bounds(stream, limits):
    """Check directory size/count before ZipFile constructs its in-memory index."""
    stream.seek(0, 2)
    size = stream.tell()
    if size > limits.archive_bytes:
        raise AuditError("archive_limit")
    stream.seek(0)
    magic = stream.read(8)
    if magic == bytes.fromhex("d0cf11e0a1b11ae1"):
        raise AuditError("encrypted_or_legacy", 2)
    if magic[:4] != b"PK\x03\x04":
        raise AuditError("bad_zip", 2)
    stream.seek(max(0, size - 65_557))
    tail = stream.read()
    marker = tail.rfind(b"PK\x05\x06")
    if marker < 0 or len(tail) - marker < 22:
        raise AuditError("bad_zip", 2)
    _, disk, directory_disk, disk_entries, entries, length, base, comment = struct.unpack_from(
        "<4s4H2LH", tail, marker
    )
    end = size - len(tail) + marker
    if not disk and not directory_disk and marker + 22 + comment == len(tail):
        if marker >= 20 and tail[marker - 20:marker - 16] == b"PK\x06\x07":
            _, zip_disk, offset, disks = struct.unpack_from("<4sLQL", tail, marker - 20)
            if zip_disk or disks != 1 or offset + 56 != end - 20:
                raise AuditError("bad_zip", 2)
            stream.seek(offset)
            sig, record_size, _, _, d1, d2, disk_entries, entries, length, base = struct.unpack(
                "<4sQ2H2L4Q", stream.read(56)
            )
            if sig != b"PK\x06\x06" or record_size != 44 or d1 or d2:
                raise AuditError("bad_zip", 2)
            end = offset
        if disk_entries != entries or base + length != end:
            raise AuditError("bad_zip", 2)
        if entries > limits.entries or length > limits.central_bytes:
            raise AuditError("directory_limit")
        if not entries:
            raise AuditError("bad_zip", 2)
        stream.seek(0)
        return size
    raise AuditError("bad_zip", 2)


class BoundedReader:
    def __init__(self, stream, package, size):
        self.stream = stream
        self.package = package
        self.size = size
        self.count = 0

    def read(self, amount=65536):
        check = getattr(self.package, "check", None)
        if check: check()
        block = self.stream.read(min(65536, amount) if amount >= 0 else 65536)
        self.count += len(block)
        self.package.read_bytes += len(block)
        if self.count > self.size or self.package.read_bytes > self.package.limits.read_bytes:
            raise AuditError("read_limit")
        return block


def _to_raw(name):
    return name[1:] if name.startswith("{") else name


# Retain row/cell coordinates and formula anchors but omit value subtrees.
# The record remains active so every node and character still consumes budget.
FORMULA_PREFIX = object()


class XmlRecords:
    """Build subtrees only for selected records and cap text inside callbacks."""
    def __init__(self, package, roots, retain, track, conditional=None, track_conditional=None):
        self.package = package
        self.limits = package.limits
        self.scope = getattr(package, "string_scope", None)
        self._capture = None
        self.roots = roots
        self.retain = retain
        self.track = track
        self.conditional = conditional or {}
        self.track_conditional = track_conditional or {}
        self.retain_depths = {len(path)+1 for path in retain}
        self.track_depths = {len(path)+1 for path in track}
        self.depths = self.retain_depths | self.track_depths
        self.max_interesting_depth = max(self.depths, default=0)
        self.stack = []
        self.names = []
        self.pending = []
        self.record = self.nodes = self.chars = self.progress = 0
        self.root_seen = False
        self.distinct_names = set()
        self._fix = {}
        self._raw_roots = {_to_raw(t) for t in roots}
        self._raw_retain = {tuple(_to_raw(s) for s in p) for p in retain}
        self._raw_track = {tuple(_to_raw(s) for s in p) for p in track}
        self._raw_cond = {tuple(_to_raw(s) for s in p): fn for p, fn in self.conditional.items()}
        self._raw_track_cond = {tuple(_to_raw(s) for s in p): fn for p, fn in self.track_conditional.items()}
        self._clark_by_raw_path = {tuple(_to_raw(s) for s in p): p for p in (*retain, *track)}
        self._depth = 0
        self._char_stack = []
        self._tracked_at = {}
        self._prefix = False

    def note_name(self, name):
        if name in self.distinct_names:
            return
        if len(name) > 512 or len(self.distinct_names) >= self.limits.xml_names:
            raise AuditError("xml_limit")
        self.distinct_names.add(name)

    def start_ns(self, prefix, uri):
        self.note_name(prefix or "")
        self.note_name(uri or "")

    def end_ns(self, prefix):
        pass

    def start_expat_preflight(self, tag, attr_list):
        self.progress += 1
        self.package.nodes += 1
        depth = self._depth + 1
        self._depth = depth
        if depth > self.limits.xml_depth or self.package.nodes > self.limits.xml_nodes:
            raise AuditError("xml_limit")
        fix = self._fix
        clark_tag = fix.get(tag)
        if clark_tag is None:
            clark_tag = "{" + tag if "}" in tag else tag
            self.note_name(clark_tag)
            fix[tag] = clark_tag
        if not self.root_seen:
            self.root_seen = True
            if tag not in self._raw_roots:
                raise AuditError("xml_root", 2)
        if attr_list:
            size = 0
            for i in range(0, len(attr_list), 2):
                k = attr_list[i]
                ck = fix.get(k)
                if ck is None:
                    ck = "{" + k if "}" in k else k
                    self.note_name(ck)
                    fix[k] = ck
                size += len(ck) + len(attr_list[i + 1])
            if size > self.limits.record_chars:
                raise AuditError("xml_record_limit")
        if self.scope is not None:
            if depth == 3:
                self._row_visible = False
                if tag in self.scope.rows and self.names[-1] in self.scope.data:
                    self._row_visible = self.scope.row(attr_list)
            elif depth == 4:
                self._capture = None
                if self._row_visible and tag in self.scope.cells and "s" in attr_list:
                    self._capture = self.scope.cell(attr_list)
            elif depth == 5:
                self._in_value = self._capture is not None and tag in self.scope.values
        self._char_stack.append(0)
        if depth <= self.max_interesting_depth:
            self.names.append(tag)
            if depth in self.track_depths:
                path = tuple(self.names[1:])
                if path in self._raw_track:
                    clark_attrs = ({fix[attr_list[i]]: attr_list[i + 1] for i in range(0, len(attr_list), 2)}
                                   if attr_list else {})
                    filter_track = self._raw_track_cond.get(path)
                    if filter_track is None or filter_track(clark_attrs):
                        self._tracked_at[depth] = (self._clark_by_raw_path[path], Element(clark_tag, clark_attrs))

    def data_expat_preflight(self, text):
        self.progress += 1
        if self.scope is not None and self._depth == 5 and self._in_value:
            self._capture.append(text)
        if self._char_stack:
            total = self._char_stack[-1] + len(text)
            if total > self.limits.record_chars:
                raise AuditError("xml_record_limit")
            self._char_stack[-1] = total

    def end_expat_preflight(self, tag):
        self.progress += 1
        depth = self._depth
        self._depth = depth - 1
        if self.scope is not None and depth == 4 and self._capture:
            self.scope.add("".join(self._capture))
            self._capture = None
        self._char_stack.pop()
        if depth <= self.max_interesting_depth:
            if depth in self._tracked_at:
                self.pending.append(self._tracked_at.pop(depth))
            self.names.pop()

    def start_expat(self, tag, attr_list):
        self.progress += 1
        self.package.nodes += 1
        depth = len(self.stack) + 1
        if depth > self.limits.xml_depth or self.package.nodes > self.limits.xml_nodes:
            raise AuditError("xml_limit")
        fix = self._fix
        clark_tag = fix.get(tag)
        if clark_tag is None:
            clark_tag = "{" + tag if "}" in tag else tag
            self.note_name(clark_tag)
            fix[tag] = clark_tag
        if not self.root_seen:
            self.root_seen = True
            if tag not in self._raw_roots:
                raise AuditError("xml_root", 2)
        self.names.append(tag)
        size = 0
        if attr_list:
            for i in range(0, len(attr_list), 2):
                k = attr_list[i]
                ck = fix.get(k)
                if ck is None:
                    ck = "{" + k if "}" in k else k
                    self.note_name(ck)
                    fix[k] = ck
                size += len(ck) + len(attr_list[i + 1])
            if size > self.limits.record_chars:
                raise AuditError("xml_record_limit")
        path = None
        clark_attrs = None
        if not self.record:
            if depth in self.depths:
                path = tuple(self.names[1:])
                if path in self._raw_retain:
                    allowed = self._raw_cond.get(path)
                    if allowed is None:
                        self.record = depth
                        self.nodes = self.chars = 0
                    else:
                        clark_attrs = ({fix[attr_list[i]]: attr_list[i + 1] for i in range(0, len(attr_list), 2)}
                                       if attr_list else {})
                        decision = allowed(clark_attrs)
                        if decision:
                            self._prefix = decision is FORMULA_PREFIX
                            self.record = depth
                            self.nodes = self.chars = 0
        elif depth in self.track_depths:
            path = tuple(self.names[1:])
        element = None
        if self.record and (not self._prefix or depth == self.record or
                            (depth == self.record + 1 and tag.endswith("}c")) or
                            (depth == self.record + 2 and tag.endswith("}f") and self.stack[-1][0] is not None)):
            if clark_attrs is None:
                clark_attrs = ({fix[attr_list[i]]: attr_list[i + 1] for i in range(0, len(attr_list), 2)}
                               if attr_list else {})
            element = Element(clark_tag, clark_attrs)
        elif path in self._raw_track:
            if clark_attrs is None:
                clark_attrs = ({fix[attr_list[i]]: attr_list[i + 1] for i in range(0, len(attr_list), 2)}
                               if attr_list else {})
            filter_track = self._raw_track_cond.get(path)
            if filter_track is None or filter_track(clark_attrs):
                element = Element(clark_tag, clark_attrs)
        if self.record:
            self.nodes += 1
            self.chars += size
            if self.nodes > self.limits.record_nodes or self.chars > self.limits.record_chars:
                raise AuditError("xml_record_limit")
            if depth > self.record and element is not None:
                self.stack[-1][0].append(element)
        self.stack.append([element, [], 0, path])

    def end_expat(self, tag):
        self.progress += 1
        depth = len(self.stack)
        element, text, _, path = self.stack.pop()
        if element is not None and text:
            element.text = "".join(text)
        if element is not None:
            if depth == self.record:
                clark_path = self._clark_by_raw_path.get(path)
                if clark_path is not None:
                    self.pending.append((clark_path, element))
            elif path in self._raw_track:
                self.pending.append((self._clark_by_raw_path[path], element))
        self.names.pop()
        if depth == self.record:
            self.record = 0
            self._prefix = False

    def start(self, tag, attributes):
        self.progress += 1
        distinct = self.distinct_names
        if tag not in distinct:
            self.note_name(tag)
        if not self.root_seen:
            self.root_seen = True
            if tag not in self.roots:
                raise AuditError("xml_root", 2)
        self.package.nodes += 1
        depth = len(self.stack) + 1
        if depth > self.limits.xml_depth or self.package.nodes > self.limits.xml_nodes:
            raise AuditError("xml_limit")
        self.names.append(tag)
        size = 0
        if attributes:
            for key, value in attributes.items():
                if key not in distinct:
                    self.note_name(key)
                size += len(key) + len(value)
            if size > self.limits.record_chars:
                raise AuditError("xml_record_limit")
        path = None
        if not self.record:
            if depth in self.depths:
                path = tuple(self.names[1:])
                if path in self.retain:
                    allowed = self.conditional.get(path)
                    if allowed is None or allowed(attributes):
                        self.record = depth
                        self.nodes = self.chars = 0
        elif depth in self.track_depths:
            path = tuple(self.names[1:])
        element = None
        if self.record or (path in self.track and (
            (filter_track := self.track_conditional.get(path)) is None or filter_track(attributes)
        )):
            # Conditional tracking can keep only the attributes of excluded rows.
            element = Element(tag, attributes)
        if self.record:
            self.nodes += 1
            self.chars += size
            if self.nodes > self.limits.record_nodes or self.chars > self.limits.record_chars:
                raise AuditError("xml_record_limit")
            if depth > self.record:
                self.stack[-1][0].append(element)
        self.stack.append([element, [], 0])

    def data(self, text):
        self.progress += 1
        if not self.stack:
            return
        node = self.stack[-1]
        nlen = len(text)
        node[2] += nlen
        if self.record:
            self.chars += nlen
            if node[2] > self.limits.record_chars or self.chars > self.limits.record_chars:
                raise AuditError("xml_record_limit")
            if node[0] is not None:
                node[1].append(text)
        elif node[2] > self.limits.record_chars:
            raise AuditError("xml_record_limit")

    def end(self, tag):
        self.progress += 1
        depth = len(self.stack)
        element, text, _ = self.stack.pop()
        if element is not None and text:
            element.text = "".join(text)
        if depth == self.record or depth in self.track_depths:
            path = tuple(self.names[1:])
            if element is not None and (path in self.track or depth == self.record):
                self.pending.append((path, element))
        self.names.pop()
        if depth == self.record:
            self.record = 0

    def close(self):
        return None


class RootFound(Exception):
    pass


class RootOnly:
    def start(self, tag, attributes):
        raise RootFound(tag)


class Package:
    def __init__(self, stream, limits):
        self.limits = limits
        self.size = central_bounds(stream, limits)
        self.zip = ZipFile(stream, "r")
        self.read_bytes = 0
        self.nodes = 0
        self.expanded = 0
        self.members = {}
        try:
            self._validate()
        except BaseException:
            self.zip.close()
            raise

    def _validate(self):
        seen = set()
        offsets = set()
        for info in self.zip.infolist():
            name = validate_member(info.orig_filename)
            key = name.casefold()
            if info.orig_filename != info.filename or key in seen or info.header_offset in offsets:
                raise AuditError("zip_duplicate")
            seen.add(key)
            offsets.add(info.header_offset)
            kind = S_IFMT(info.external_attr >> 16)
            if (
                kind not in (0, S_IFREG, S_IFDIR)
                or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                or info.flag_bits & ~0x80E
                or info.header_offset < 0
                or info.header_offset + 30 + info.compress_size > self.zip.start_dir
            ):
                raise AuditError("zip_entry")
            if info.is_dir():
                if info.file_size:
                    raise AuditError("zip_entry")
            else:
                self.members[name] = info
            self.expanded += info.file_size
            if info.file_size > self.limits.part_bytes or self.expanded > self.limits.expanded_bytes:
                raise AuditError("expansion_limit")
            if info.file_size > self.limits.ratio * max(info.compress_size, 1):
                raise AuditError("ratio_limit")
        if len(seen) > self.limits.entries:
            raise AuditError("directory_limit")
        files = {name.casefold() for name in self.members}
        for name in self.members:
            if any(parent.as_posix().casefold() in files for parent in PurePosixPath(name).parents):
                raise AuditError("zip_path")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.zip.close()

    @contextmanager
    def open(self, part):
        if part not in self.members:
            raise AuditError("missing_part", 2)
        info = self.members[part]
        with self.zip.open(info, "r") as stream:
            yield BoundedReader(stream, self, info.file_size)

    def binary(self, part):
        if self.members[part].file_size > self.limits.optional_bytes:
            raise AuditError("optional_limit", 3)
        with self.open(part) as stream:
            data = bytearray()
            while block := stream.read():
                data.extend(block)
            return bytes(data)

    def root_tag(self, part):
        """Inspect only an XML root name. No custom XML payload is retained."""
        if DefusedXMLParser is None:
            raise AuditError("xml_dependency", 3)
        parser = DefusedXMLParser(target=RootOnly(), forbid_dtd=True,
                                  forbid_entities=True, forbid_external=True)
        try:
            with self.open(part) as stream:
                while block := stream.read(2048):
                    if stream.count > 65536:
                        raise AuditError("xml_record_limit")
                    parser.feed(block)
                parser.close()
        except RootFound as found:
            return found.args[0]
        except DefusedXmlException:
            raise AuditError("xml_forbidden") from None
        except ParseError:
            raise AuditError("xml_invalid", 2) from None
        raise AuditError("xml_invalid", 2)

    def records(self, part, root_tags, retain=(), track=(), conditional=None, track_conditional=None):
        """Feed defused XML incrementally. Consumed records are never kept by a parent."""
        if DefusedXMLParser is None:
            raise AuditError("xml_dependency", 3)
        target = XmlRecords(self, root_tags, retain, track, conditional, track_conditional)
        parser = DefusedXMLParser(target=target, forbid_dtd=True,
                                  forbid_entities=True, forbid_external=True)
        expat = getattr(parser, "parser", None)
        if expat is not None:
            if not retain:
                expat.StartElementHandler = target.start_expat_preflight
                expat.EndElementHandler = target.end_expat_preflight
                expat.CharacterDataHandler = target.data_expat_preflight
            else:
                expat.StartElementHandler = target.start_expat
                expat.EndElementHandler = target.end_expat
                expat.CharacterDataHandler = target.data
            expat.StartNamespaceDeclHandler = target.start_ns
            expat.EndNamespaceDeclHandler = None
        stalled = 0
        try:
            with self.open(part) as stream:
                while block := stream.read():
                    progress = target.progress
                    parser.feed(block)
                    stalled = 0 if target.progress != progress else stalled + len(block)
                    if stalled > self.limits.record_chars:
                        raise AuditError("xml_record_limit")
                    yield from target.pending
                    target.pending.clear()
                parser.close()
                yield from target.pending
        except DefusedXmlException:
            raise AuditError("xml_forbidden") from None
        except ParseError:
            raise AuditError("xml_invalid", 2) from None
