"""Bounded admission helpers for desktop spreadsheet loading."""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Sequence

_MIB = 1024 * 1024
_MIN_THRESHOLD = 16 * _MIB
_MAX_THRESHOLD = 64 * _MIB
_MEMORY_DIVISOR = 32
_PART_PENALTY = _MIB


class _MemoryStatusEx(ctypes.Structure):
    """Mirror the Win32 MEMORYSTATUSEX structure."""

    _fields_ = [
        ("dwLength", ctypes.c_uint32),
        ("dwMemoryLoad", ctypes.c_uint32),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


def choose_first(
    candidates: Sequence[tuple[str, int]], requested: str | None = None
) -> str | None:
    """Return the valid requested name, else the earliest largest candidate."""
    if requested is not None and any(name == requested for name, _ in candidates):
        return requested
    if not candidates:
        return None
    return max(candidates, key=lambda candidate: candidate[1])[0]


def progressive(
    candidates: Sequence[tuple[str, int]], free_bytes: int | None
) -> bool:
    """Return whether validation of non-target parts should be deferred.

    The threshold grows with available memory and shrinks by 1 MiB for each
    part beyond two, within 16 to 64 MiB. Unknown memory uses the minimum.
    """
    count = len(candidates)
    if count < 2:
        return False
    total = sum(size for _, size in candidates)
    threshold = _MIN_THRESHOLD
    if free_bytes is not None:
        scaled = free_bytes // _MEMORY_DIVISOR - (count - 2) * _PART_PENALTY
        threshold = max(_MIN_THRESHOLD, min(scaled, _MAX_THRESHOLD))
    return total > threshold


def windows_headroom() -> int | None:
    """Return available physical bytes, or None if unsupported or unavailable."""
    if sys.platform != "win32":
        return None
    try:
        query = ctypes.WinDLL("kernel32").GlobalMemoryStatusEx
        query.argtypes = [ctypes.POINTER(_MemoryStatusEx)]
        query.restype = ctypes.c_int
        status = _MemoryStatusEx()
        status.dwLength = ctypes.sizeof(status)
        if not query(ctypes.byref(status)):
            return None
        return int(status.ullAvailPhys)
    except (AttributeError, OSError, ctypes.ArgumentError):
        return None
