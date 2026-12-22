"""Adaptive bounded RAM cache, optional isolated temporary disk store, and resource manager."""
from __future__ import annotations

import atexit
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import threading
from typing import Any, Callable, TypeVar
import uuid
import weakref

from src.security import AuditError, local_path

from .diagnostics import _check_storage_policy

_T = TypeVar("_T")
_SESSION_PREFIX = ".excellens_session_"
_MIB = 1 << 20
_DISK_FLOOR = 8 << 30


def physical_memory_mb():
    """Total and currently available physical memory. Unknown hosts use the lowest tier."""
    try:
        if os.name == "nt":
            import ctypes
            status = (ctypes.c_ulonglong * 8)()
            status[0] = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return status[1] >> 20, status[2] >> 20
        else:
            stats = {line.split(":")[0]: int(line.split()[1]) // 1024
                     for line in Path("/proc/meminfo").read_text().splitlines()
                     if line.startswith(("MemTotal:", "MemAvailable:"))}
            return stats["MemTotal"], stats["MemAvailable"]
    except (OSError, AttributeError, KeyError, ValueError):
        pass
    return 4096, 1024


def ram_tier(total, available):
    ceiling = min(total // 8, available // 4)
    return max((x for x in (512, 1024, 2048, 3072, 4096) if x <= ceiling), default=512)


class _Automatic(int):
    """A resolved setting that keeps its auto mode through dataclasses.replace."""


def _automatic_ram():
    # The budget covers this whole process, so memory that it already holds is not a loss of headroom.
    total, available = physical_memory_mb()
    return _Automatic(ram_tier(total, available + int(get_process_rss_mb() or 0)))


def _disk_capacity(root):
    root = _validate_temp_root(root)
    if not os.access(root, os.W_OK):
        raise PermissionError("temp_storage")
    return max(0, (shutil.disk_usage(root).free - _DISK_FLOOR) // _MIB)


def _resolve(config):
    ram = _automatic_ram() if isinstance(config.ram_budget_mb, _Automatic) else config.ram_budget_mb
    disk = config.disk_quota_mb
    if isinstance(disk, _Automatic):
        quota = 0
        if config.allow_temp_disk_cache and config.temp_disk_root:
            try:
                room = min(1024, ram // 2, _disk_capacity(config.temp_disk_root) // 4)
                quota = max((x for x in (16, 32, 64, 128, 256, 512, 1024) if x <= room), default=0)
            except (OSError, AuditError):
                pass
        disk = _Automatic(quota)
    return replace(config, ram_budget_mb=ram, disk_quota_mb=disk)



@dataclass(frozen=True, slots=True)
class ResourceConfig:
    """Configurable session resource limits with conservative automatic defaults."""

    ram_budget_mb: int = field(default_factory=_automatic_ram)
    resource_profile: str = "automatic"
    page_cache_max_entries: int = 24
    allow_temp_disk_cache: bool = False
    temp_disk_root: Path | None = None
    disk_quota_mb: int = _Automatic(0)
    quick_scan_cells_per_sheet: int = 2_000
    adaptive_cells_per_sheet: int = 200_000
    adaptive_workbook_budget: int = 1_500_000
    deep_scan_cells_per_sheet: int = 1_000_000

    @property
    def automatic_ram(self):
        return isinstance(self.ram_budget_mb, _Automatic)

    @property
    def automatic_disk(self):
        return isinstance(self.disk_quota_mb, _Automatic)


def _pid_alive(pid: int) -> bool:
    """Return True if a process with the given PID appears alive on this host."""
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            from ctypes import windll

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            handle = windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                err = windll.kernel32.GetLastError()
                # ERROR_ACCESS_DENIED (5) means process exists under another context
                return err == 5
            try:
                from ctypes import byref, c_ulong

                exit_code = c_ulong(0)
                if windll.kernel32.GetExitCodeProcess(handle, byref(exit_code)):
                    return exit_code.value == STILL_ACTIVE
                return True
            finally:
                windll.kernel32.CloseHandle(handle)
        except Exception:
            return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _validate_temp_root(temp_root: Path) -> Path:
    """Ensure temporary disk storage is strictly inside an existing authorized local folder."""
    local_path(temp_root)
    policy_issue = _check_storage_policy(temp_root, "en")
    if policy_issue is not None:
        raise AuditError(policy_issue.code, 2)
    if not temp_root.is_dir():
        raise AuditError("output_required", 2)
    return temp_root


def cleanup_abandoned_sessions(temp_root: Path) -> list[str]:
    """Remove only abandoned ExcelLens-owned session directories whose owning PID is dead.

    Standard filesystem deletion is used and does not claim secure physical erasure.
    """
    warnings: list[str] = []
    try:
        validated = _validate_temp_root(temp_root)
    except Exception:
        return ["Temporary storage root unavailable for session cleanup."]

    try:
        entries = list(validated.iterdir())
    except OSError as exc:
        return [f"Could not inspect temporary directory ({type(exc).__name__})."]

    current_pid = os.getpid()
    for entry in entries:
        if entry.is_symlink() or entry.is_junction() or not entry.is_dir() or not entry.name.startswith(_SESSION_PREFIX):
            continue
        meta_file = entry / "session.json"
        if meta_file.is_symlink() or not meta_file.is_file():
            continue
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(meta, dict) or meta.get("app") != "excellens":
            continue
        pid = meta.get("pid")
        if not isinstance(pid, int) or pid == current_pid or _pid_alive(pid):
            continue
        try:
            shutil.rmtree(entry)
        except OSError as exc:
            warnings.append(f"Abandoned session cleanup incomplete ({type(exc).__name__}).")
    return warnings


class BoundedLRUCache:
    """Thread-safe bounded LRU cache enforcing both entry count and estimated byte limits."""

    def __init__(self, max_entries: int, max_bytes: int) -> None:
        self._max_entries = max(1, int(max_entries))
        self._max_bytes = max(64 * 1024, int(max_bytes))
        self._lock = threading.RLock()
        self._items: OrderedDict[Any, tuple[Any, int]] = OrderedDict()
        self._total_bytes = 0
        self.hits = 0
        self.misses = 0
        self.evictions = 0

    def reconfigure(self, max_entries: int, max_bytes: int) -> None:
        with self._lock:
            self._max_entries = max(1, int(max_entries))
            self._max_bytes = max(64 * 1024, int(max_bytes))
            self._evict_if_needed()

    def get(self, key: Any) -> Any | None:
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                self.misses += 1
                return None
            self._items.move_to_end(key)
            self.hits += 1
            return entry[0]

    def put(self, key: Any, value: Any, size_bytes: int = 4096) -> None:
        est = max(64, int(size_bytes))
        with self._lock:
            old = self._items.pop(key, None)
            if old is not None:
                self._total_bytes -= old[1]
            self._items[key] = (value, est)
            self._total_bytes += est
            self._evict_if_needed()

    def _evict_if_needed(self) -> None:
        while self._items and (
            len(self._items) > self._max_entries or self._total_bytes > self._max_bytes
        ):
            _, (_, sz) = self._items.popitem(last=False)
            self._total_bytes = max(0, self._total_bytes - sz)
            self.evictions += 1

    def evict_fraction(self, fraction: float = 0.5) -> None:
        with self._lock:
            target = max(0, int(len(self._items) * (1.0 - max(0.1, min(0.95, fraction)))))
            while len(self._items) > target and self._items:
                _, (_, sz) = self._items.popitem(last=False)
                self._total_bytes = max(0, self._total_bytes - sz)
                self.evictions += 1

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._total_bytes = 0

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "entries": len(self._items),
                "bytes": self._total_bytes,
                "hits": self.hits,
                "misses": self.misses,
                "evictions": self.evictions,
            }


class TempSessionStore:
    """Isolated application-owned temporary SQLite session store within an authorized directory."""

    def __init__(self, temp_root: Path, quota_mb: int = 128) -> None:
        self._root = _validate_temp_root(temp_root)
        quota = min(1024, int(quota_mb), _disk_capacity(self._root))
        if quota < 8:
            raise AuditError("temp_storage", 5)
        self._quota_bytes = quota * _MIB
        self._spooled = 0
        self.cleanup_warnings: list[str] = cleanup_abandoned_sessions(self._root)
        self._session_dir = self._root / f"{_SESSION_PREFIX}{os.getpid()}_{uuid.uuid4().hex[:8]}"
        self._session_dir.mkdir(parents=False, exist_ok=False)
        self._lock = threading.RLock()
        self._conn = None
        self._closed = False
        try:
            self._open_database()
        except Exception:
            self.close()
            raise
        atexit.register(self.close)

    def _open_database(self):
        meta = {
            "app": "excellens",
            "pid": os.getpid(),
            "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        (self._session_dir / "session.json").write_text(
            json.dumps(meta, indent=2),
            encoding="utf-8",
        )
        self._db_path = self._session_dir / "session_cache.sqlite"
        self._conn = sqlite3.connect(
            str(self._db_path),
            check_same_thread=False,
        )
        page_sz = self._conn.execute("PRAGMA page_size").fetchone()[0]
        self._page_size = page_sz
        max_pages = (self._quota_bytes - 4096) // page_sz
        self._conn.execute("PRAGMA journal_mode=MEMORY")
        self._conn.execute("PRAGMA temp_store=MEMORY")
        self._conn.execute(f"PRAGMA max_page_count={max_pages}")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS kv_cache (ns TEXT NOT NULL, k TEXT NOT NULL, v TEXT NOT NULL, PRIMARY KEY (ns, k))"
        )
        self._conn.commit()

    @property
    def session_dir(self) -> Path:
        return self._session_dir

    def reserve_spool(self, size, check_free):
        with self._lock:
            if self._closed or self._spooled + size + self.disk_usage_bytes() + 4096 > self._quota_bytes:
                raise AuditError("temp_storage", 5)
            if check_free and shutil.disk_usage(self._root).free < _DISK_FLOOR + self._quota_bytes - self._spooled:
                raise AuditError("temp_storage", 5)
            self._spooled += size

    def release_spool(self, size):
        with self._lock:
            self._spooled -= size

    def put_json(self, namespace: str, key: str, payload: Any) -> bool:
        with self._lock:
            if self._closed or self._conn is None:
                return False
            try:
                room = self._quota_bytes - self._spooled - 4096
                if shutil.disk_usage(self._root).free < _DISK_FLOOR + room - self.disk_usage_bytes():
                    return False
                self._conn.execute(f"PRAGMA max_page_count={room // self._page_size}")
                raw = json.dumps(payload, ensure_ascii=False)
                if len(raw) > room:
                    return False
                self._conn.execute(
                    "INSERT OR REPLACE INTO kv_cache (ns, k, v) VALUES (?, ?, ?)",
                    (namespace, key, raw),
                )
                self._conn.commit()
                return True
            except (sqlite3.Error, OSError):
                try:
                    self._conn.rollback()
                except sqlite3.Error:
                    pass
                return False

    def get_json(self, namespace: str, key: str) -> Any | None:
        with self._lock:
            if self._closed or self._conn is None:
                return None
            try:
                row = self._conn.execute(
                    "SELECT v FROM kv_cache WHERE ns=? AND k=?",
                    (namespace, key),
                ).fetchone()
                return json.loads(row[0]) if row else None
            except (sqlite3.Error, json.JSONDecodeError):
                return None

    def disk_usage_bytes(self) -> int:
        with self._lock:
            if self._closed or not self._db_path.is_file():
                return 0
            try:
                return self._db_path.stat().st_size
            except OSError:
                return 0

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            atexit.unregister(self.close)
            if self._conn is not None:
                try:
                    self._conn.close()
                except sqlite3.Error:
                    pass
                self._conn = None
            if self._session_dir.exists():
                try:
                    shutil.rmtree(self._session_dir)
                except OSError as exc:
                    self.cleanup_warnings.append(
                        f"Session temporary folder removal failed ({type(exc).__name__}); standard deletion only."
                    )


def get_process_rss_mb() -> float | None:
    """Measure current process working-set RSS in MiB without external dependencies."""
    if os.name == "nt":
        try:
            import ctypes
            # Two DWORDs followed by eight SIZE_T counters.
            class_size = ctypes.sizeof(ctypes.c_size_t)
            pmc = (ctypes.c_size_t * (8 + 8 // class_size))()
            pmc[0] = ctypes.sizeof(pmc)
            proc = ctypes.c_void_p(-1)  # Current-process pseudo-handle, pointer-sized on Win64.
            if ctypes.windll.psapi.GetProcessMemoryInfo(proc, ctypes.byref(pmc), ctypes.sizeof(pmc)):
                return round(pmc[8 // class_size + 1] / (1024 * 1024), 2)
        except Exception:
            return None
    return None


def estimate_page_bytes(page: Any) -> int:
    """Rough bounded RAM estimate for a cached SheetPage."""
    rows = getattr(page, "rows", None)
    if not rows:
        return 2048
    cell_count = sum(len(r) for r in rows)
    return 2048 + cell_count * 160


class ResourceManager:
    """Coordinates bounded RAM caches, string/formula interning, and optional temp session store."""

    def __init__(self, config: ResourceConfig | None = None) -> None:
        self.config = _resolve(config or ResourceConfig())
        self._baseline = int((get_process_rss_mb() or 32) * _MIB)
        ram_bytes = max(32, int(self.config.ram_budget_mb)) * 1024 * 1024
        self.page_cache = BoundedLRUCache(
            max_entries=self.config.page_cache_max_entries,
            max_bytes=int(ram_bytes * 0.45),
        )
        self.observation_cache = BoundedLRUCache(
            max_entries=48,
            max_bytes=int(ram_bytes * 0.25),
        )
        self.xray_cache = BoundedLRUCache(
            max_entries=32,
            max_bytes=int(ram_bytes * 0.20),
        )
        self.ast_cache = BoundedLRUCache(
            max_entries=2048,
            max_bytes=int(ram_bytes * 0.10),
        )
        self._lock = threading.RLock()
        self._intern_pool: dict[str, str] = {}
        self._native_reserved_bytes = self._snapshot_bytes = self._workers = 0
        self._transport_bytes = 0
        self._reclaimers: list[Callable[[], int]] = []
        self._sessions = weakref.WeakSet()
        self.last_refusal: tuple[str, ...] = ()
        self._min_xray_entries = 32
        self._temp_store: TempSessionStore | None = None
        self.cleanup_warnings: list[str] = []
        self._init_temp_store()
        self._resize_caches()

    @property
    def lock(self):
        return self._lock

    def register_session(self, session) -> None:
        with self._lock:
            self._sessions.add(session)

    def retire_session(self, session) -> None:
        """A closed session clears shared caches only when no other session is using them."""
        with self._lock:
            self._sessions.discard(session)
            if not self._sessions:
                self.clear_workbook_caches()

    def closing_sessions(self) -> int:
        with self._lock:
            return sum(1 for session in self._sessions if session.closed)

    def reserve_transport(self, size: int) -> bool:
        """Reserve an optional source buffer only if three quarters of the headroom stay free."""
        with self._lock:
            if size > self.available_bytes() // 4:
                return False
            self._transport_bytes += size
            self._resize_caches()
            return True

    def add_reclaimer(self, release: Callable[[], int]) -> None:
        with self._lock:
            self._reclaimers.append(release)

    def remove_reclaimer(self, release: Callable[[], int]) -> None:
        with self._lock:
            if release in self._reclaimers:
                self._reclaimers.remove(release)

    def reclaim(self) -> int:
        """Drop optional source buffers. Their readers continue from the original file."""
        with self._lock:
            return sum(release() for release in tuple(self._reclaimers))

    def ensure_available(self, amount: int) -> bool:
        with self._lock:
            if amount <= self.available_bytes():
                return True
            self.trim_if_needed()
            if amount <= self.available_bytes():
                return True
            return bool(self.reclaim()) and amount <= self.available_bytes()

    def refusal(self, operation: str, amount: int) -> AuditError:
        """Describe a refused reservation with sizes only."""
        with self._lock:
            mode = "automatic" if self.config.automatic_ram else "manual"
            self.last_refusal = (
                f"operation={operation}", f"requested_mib={amount / _MIB:.1f}",
                f"budget_mib={self.config.ram_budget_mb} ({mode})",
                f"used_mib={self.estimated_ram_bytes() / _MIB:.0f}",
                f"free_physical_mib={physical_memory_mb()[1]}",
                f"native_mib={self._native_reserved_bytes / _MIB:.0f}",
                f"snapshot_mib={self._snapshot_bytes / _MIB:.0f}",
                f"source_buffer_mib={self._transport_bytes / _MIB:.0f}",
                f"closing_workbooks={self.closing_sessions()}",
            )
            return AuditError("memory_limit", 3, self.last_refusal)

    def refresh(self):
        with self._lock:
            self.reconfigure(self.config)

    def _headroom(self):
        # Worker scratch and UI event queues may allocate before the next RSS sample.
        return (8 + 4 * self._workers) * _MIB

    def ensure_xray_capacity(self, sheet_count: int) -> None:
        """Raise the entry count without expanding the byte allowance."""
        with self._lock:
            self._min_xray_entries = max(self._min_xray_entries, int(sheet_count) + 8)
            self._resize_caches()

    def _resize_caches(self):
        limit = self.config.ram_budget_mb * _MIB
        remaining = max(0, limit - self._headroom() - self._baseline
                        - self._native_reserved_bytes - self._snapshot_bytes - self._transport_bytes)
        remaining = min(remaining, limit // 3)
        self.page_cache.reconfigure(self.config.page_cache_max_entries, int(remaining * .45))
        self.observation_cache.reconfigure(48, int(remaining * .25))
        self.xray_cache.reconfigure(self._min_xray_entries, int(remaining * .20))
        self.ast_cache.reconfigure(2048, int(remaining * .10))

    def adjust_usage(self, kind, delta):
        """Account for overlapping sessions until each owner releases its own reservations."""
        with self._lock:
            if kind == "workers":
                if delta > 0 and self._workers + delta > 2:
                    raise AuditError("worker_limit", 3)
                if delta > 0 and not self.ensure_available(delta * 4 * _MIB):
                    raise self.refusal("scan_worker", delta * 4 * _MIB)
                self._workers += delta
                self._resize_caches()
                return
            if delta > 0 and not self.ensure_available(delta):
                raise self.refusal({"memory": "native_engine"}.get(kind, kind), delta)
            if kind == "snapshot":
                self._snapshot_bytes += delta
            elif kind == "transport":
                self._transport_bytes += delta
            else:
                self._native_reserved_bytes += delta
            self._resize_caches()

    def _init_temp_store(self) -> None:
        if self._temp_store is not None:
            self._temp_store.close()
            self.cleanup_warnings.extend(self._temp_store.cleanup_warnings)
            self._temp_store = None
        if self.config.allow_temp_disk_cache and self.config.temp_disk_root is not None:
            try:
                self._temp_store = TempSessionStore(
                    self.config.temp_disk_root,
                    quota_mb=self.config.disk_quota_mb,
                )
                self.cleanup_warnings.extend(self._temp_store.cleanup_warnings)
            except Exception as exc:
                self.cleanup_warnings.append(
                    f"Optional temporary disk cache unavailable ({type(exc).__name__}); using RAM-only mode."
                )
                self._temp_store = None

    def reconfigure(self, config: ResourceConfig) -> None:
        with self._lock:
            config = _resolve(config)
            old_temp = (self.config.allow_temp_disk_cache, self.config.temp_disk_root, self.config.disk_quota_mb)
            new_temp = (config.allow_temp_disk_cache, config.temp_disk_root, config.disk_quota_mb)
            self.config = config
            self._resize_caches()
            if old_temp != new_temp or (config.allow_temp_disk_cache and self._temp_store is None):
                self._init_temp_store()

    def intern_text(self, text: str | None) -> str:
        """Share short repeated formula/style strings without unbounded pool growth."""
        if not text:
            return ""
        if len(text) > 160:
            return text
        with self._lock:
            existing = self._intern_pool.get(text)
            if existing is not None:
                return existing
            if len(self._intern_pool) >= 16_384:
                self._intern_pool.clear()
            val = sys.intern(text)
            self._intern_pool[val] = val
            return val

    @property
    def temp_store(self) -> TempSessionStore | None:
        return self._temp_store

    def estimated_ram_bytes(self) -> int:
        with self._lock:
            tracked = (self._baseline + self._native_reserved_bytes + self._snapshot_bytes + self._transport_bytes
                       + sum(cache.stats()["bytes"] for cache in
                             (self.page_cache, self.observation_cache, self.xray_cache, self.ast_cache)))
            # RSS includes the resident portion of reservations plus Qt, Python and allocator overhead.
            resident = int((get_process_rss_mb() or 0) * _MIB)
            return max(tracked, resident) + self._headroom()

    def available_bytes(self) -> int:
        """Remaining estimated allowance after caches and all active snapshot owners."""
        with self._lock:
            free = physical_memory_mb()[1]
            return max(0, min((free - 256) * _MIB, self.config.ram_budget_mb * _MIB - self.estimated_ram_bytes()))

    def is_under_pressure(self) -> bool:
        budget = max(32, int(self.config.ram_budget_mb)) * 1024 * 1024
        return self.estimated_ram_bytes() > int(budget * 0.85)

    def trim_if_needed(self) -> None:
        if self.is_under_pressure():
            self.page_cache.evict_fraction(0.4)
            self.ast_cache.evict_fraction(0.5)

    def clear_workbook_caches(self) -> None:
        self.page_cache.clear()
        self.observation_cache.clear()
        self.xray_cache.clear()
        self.ast_cache.clear()
        with self._lock:
            self._intern_pool.clear()
            self._min_xray_entries = 32

    def summary_stats(self) -> dict[str, Any]:
        with self._lock:
            native_mb = round(self._native_reserved_bytes / (1024 * 1024), 2)
        return {
            "ram_budget_mb": self.config.ram_budget_mb,
            "estimated_ram_mb": round(self.estimated_ram_bytes() / (1024 * 1024), 2),
            "native_reserved_mb": native_mb,
            "ui_worker_headroom_mb": self._headroom() // _MIB,
            "disk_quota_mb": self._temp_store._quota_bytes // _MIB if self._temp_store else 0,
            "source_buffer_mb": round(self._transport_bytes / _MIB, 2),
            "snapshot_estimate_mb": round(self._snapshot_bytes / 1024**2, 2),
            "measured_rss_mb": get_process_rss_mb(),
            "page_cache": self.page_cache.stats(),
            "observation_cache": self.observation_cache.stats(),
            "xray_cache": self.xray_cache.stats(),
            "ast_cache": self.ast_cache.stats(),
            "temp_disk_active": self._temp_store is not None,
            "temp_disk_bytes": (self._temp_store.disk_usage_bytes() + self._temp_store._spooled) if self._temp_store else 0,
            "cleanup_warnings": list(self.cleanup_warnings[-5:]),
        }

    def close(self) -> None:
        self.clear_workbook_caches()
        if self._temp_store is not None:
            self._temp_store.close()
            self.cleanup_warnings.extend(self._temp_store.cleanup_warnings)
            self._temp_store = None


def default_session_root() -> Path:
    root = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local/share")) / "ExcelLens" / "Sessions"
    for part in (root.parent, root):
        if part.is_symlink() or part.is_junction():
            raise AuditError("temp_storage", 5)
        part.mkdir(exist_ok=True, parents=True)
    return _validate_temp_root(root)


def automatic_limits(path, profile="automatic", size=None):
    """Finite parser budgets. Expanded size is not a memory reservation."""
    from dataclasses import replace
    from src.models import Limits
    available = 1024
    if os.name == "nt":
        import ctypes
        status = (ctypes.c_ulonglong * 8)()
        status[0] = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            available = status[2] >> 20
    large = (profile == "high" or (path.stat().st_size if size is None else size) >= 32 * 1024**2) and available >= 1024 and profile != "eco"
    return replace(Limits.for_profile("large" if large else "standard"),
                   strings_bytes=min(768, max(16, available // 8)) << 20)
