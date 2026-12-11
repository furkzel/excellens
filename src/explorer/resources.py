"""Adaptive bounded RAM cache, optional isolated temporary disk store, and resource manager."""
from __future__ import annotations

import atexit
from collections import OrderedDict
from dataclasses import dataclass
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

from src.security import AuditError, local_path

from .diagnostics import _check_storage_policy

_T = TypeVar("_T")
_SESSION_PREFIX = ".excellens_session_"


@dataclass(frozen=True, slots=True)
class ResourceConfig:
    """Configurable session resource limits with conservative automatic defaults."""

    ram_budget_mb: int = 192
    page_cache_max_entries: int = 24
    allow_temp_disk_cache: bool = False
    temp_disk_root: Path | None = None
    disk_quota_mb: int = 128
    quick_scan_cells_per_sheet: int = 2_000
    adaptive_cells_per_sheet: int = 200_000
    adaptive_workbook_budget: int = 1_500_000
    deep_scan_cells_per_sheet: int = 1_000_000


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
        if not entry.is_dir() or not entry.name.startswith(_SESSION_PREFIX):
            continue
        meta_file = entry / "session.json"
        if not meta_file.is_file():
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
        self._quota_bytes = max(8, min(1024, int(quota_mb))) * 1024 * 1024
        self.cleanup_warnings: list[str] = cleanup_abandoned_sessions(self._root)
        self._session_dir = self._root / f"{_SESSION_PREFIX}{os.getpid()}_{uuid.uuid4().hex[:8]}"
        self._session_dir.mkdir(parents=False, exist_ok=False)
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
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = sqlite3.connect(
            str(self._db_path),
            check_same_thread=False,
        )
        page_sz = self._conn.execute("PRAGMA page_size").fetchone()[0]
        max_pages = max(128, self._quota_bytes // max(512, page_sz))
        self._conn.execute("PRAGMA journal_mode=MEMORY")
        self._conn.execute("PRAGMA temp_store=MEMORY")
        self._conn.execute(f"PRAGMA max_page_count={max_pages}")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS kv_cache (ns TEXT NOT NULL, k TEXT NOT NULL, v TEXT NOT NULL, PRIMARY KEY (ns, k))"
        )
        self._conn.commit()
        self._closed = False
        atexit.register(self.close)

    @property
    def session_dir(self) -> Path:
        return self._session_dir

    def put_json(self, namespace: str, key: str, payload: Any) -> bool:
        with self._lock:
            if self._closed or self._conn is None:
                return False
            try:
                raw = json.dumps(payload, ensure_ascii=False)
                self._conn.execute(
                    "INSERT OR REPLACE INTO kv_cache (ns, k, v) VALUES (?, ?, ?)",
                    (namespace, key, raw),
                )
                self._conn.commit()
                return True
            except sqlite3.Error:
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
            from ctypes import wintypes

            class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            pmc = _PROCESS_MEMORY_COUNTERS()
            pmc.cb = ctypes.sizeof(_PROCESS_MEMORY_COUNTERS)
            proc = ctypes.windll.kernel32.GetCurrentProcess()
            if ctypes.windll.psapi.GetProcessMemoryInfo(proc, ctypes.byref(pmc), pmc.cb):
                return round(pmc.WorkingSetSize / (1024 * 1024), 2)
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
        self.config = config or ResourceConfig()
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
        self._temp_store: TempSessionStore | None = None
        self.cleanup_warnings: list[str] = []
        self._init_temp_store()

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
            old_temp = (self.config.allow_temp_disk_cache, self.config.temp_disk_root, self.config.disk_quota_mb)
            new_temp = (config.allow_temp_disk_cache, config.temp_disk_root, config.disk_quota_mb)
            self.config = config
            ram_bytes = max(32, int(config.ram_budget_mb)) * 1024 * 1024
            self.page_cache.reconfigure(config.page_cache_max_entries, int(ram_bytes * 0.45))
            self.observation_cache.reconfigure(48, int(ram_bytes * 0.25))
            self.xray_cache.reconfigure(32, int(ram_bytes * 0.20))
            self.ast_cache.reconfigure(2048, int(ram_bytes * 0.10))
            if old_temp != new_temp:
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
        return (
            self.page_cache.stats()["bytes"]
            + self.observation_cache.stats()["bytes"]
            + self.xray_cache.stats()["bytes"]
            + self.ast_cache.stats()["bytes"]
        )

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

    def summary_stats(self) -> dict[str, Any]:
        return {
            "ram_budget_mb": self.config.ram_budget_mb,
            "estimated_ram_mb": round(self.estimated_ram_bytes() / (1024 * 1024), 2),
            "measured_rss_mb": get_process_rss_mb(),
            "page_cache": self.page_cache.stats(),
            "observation_cache": self.observation_cache.stats(),
            "xray_cache": self.xray_cache.stats(),
            "ast_cache": self.ast_cache.stats(),
            "temp_disk_active": self._temp_store is not None,
            "temp_disk_bytes": self._temp_store.disk_usage_bytes() if self._temp_store else 0,
            "cleanup_warnings": list(self.cleanup_warnings[-5:]),
        }

    def close(self) -> None:
        self.clear_workbook_caches()
        if self._temp_store is not None:
            self._temp_store.close()
            self.cleanup_warnings.extend(self._temp_store.cleanup_warnings)
            self._temp_store = None
