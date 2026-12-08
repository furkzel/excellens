"""Comparable Windows wall-time, Python allocation and OS memory measurements."""
import argparse
from contextlib import ExitStack
import cProfile
import ctypes
import json
from pathlib import Path
import pstats
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
import tracemalloc
from zipfile import ZipFile


def working_set():
    if sys.platform != "win32":
        return None
    from ctypes import wintypes
    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (key, ctypes.c_size_t) for key in ("peak_working_set", "working_set", "peak_paged", "paged",
                                              "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile")
        ]
    kernel = ctypes.windll.kernel32
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    value = Counters()
    value.cb = ctypes.sizeof(value)
    return value.peak_working_set if ctypes.windll.psapi.GetProcessMemoryInfo(
        wintypes.HANDLE(kernel.GetCurrentProcess()), ctypes.byref(value), value.cb
    ) else None


def phases(profiler):
    result = {}
    for (file, _, label), (prim, total, own, cumulative, _) in pstats.Stats(profiler).stats.items():
        module = Path(file).stem
        if (module, label) in {("security", "central_bounds"), ("security", "_validate"),
                               ("security", "records"), ("extractor", "load_strings"),
                               ("profiling", "observe"), ("formulas", "observe"),
                               ("formulas", "graph_stats"), ("intelligence", "discover")}:
            result[f"{module}.{label}"] = [total, round(own, 6), round(cumulative, 6)]
    return result


def bench(args, staging):
    from examples.generate_samples import write_sample
    from src.analyzer import analyze
    from src.models import Limits, Policy
    from src.reporter import write_html
    from src.security import digest

    for count in args.rows:
        source = staging / f"synthetic-{count}.xlsx"
        write_sample(source, count)
        with ZipFile(source) as package:
            expanded = sum(file.file_size for file in package.infolist())
        stats = []
        size = source.stat().st_size
        for i in range(args.repeats):
            with source.open("rb") as stream:
                start = perf_counter()
                original = digest(stream, Limits().archive_bytes)
                start_scan = perf_counter()
                result = analyze(stream, Policy(args.mode), Limits())
                start_hash = perf_counter()
                assert original == digest(stream, Limits().archive_bytes)
                end_hash = perf_counter()
            result.integrity = "verified"
            report = staging / f"report-{count}-{i}.html"
            write_html(report, result, "en")
            end = perf_counter()
            stats.append({"wall": end-start, "first_hash": start_scan-start, "analysis": start_hash-start_scan,
                          "last_hash": end_hash-start_hash, "html": end-end_hash})
        with source.open("rb") as stream:
            tracemalloc.start()
            try:
                begin = perf_counter()
                profile = analyze(stream, Policy(args.mode), Limits())
                traced = perf_counter()-begin
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
        profiler = None
        if count <= 5000:
            with source.open("rb") as stream:
                profiler = cProfile.Profile()
                profiler.runcall(analyze, stream, Policy(args.mode), Limits())
        observed = {m.label: m.value for section in ("Summary", "Audit Limits", "Formulas")
                    for m in profile.rows[section]}
        print(json.dumps({"archive": "v1" if args.v1 else "workspace", "mode": args.mode,
                          "requested_rows": count, "zip_bytes": size, "expanded_bytes": expanded,
                          "rows": observed.get("scanned_rows"), "cells": observed.get("scanned_cells"),
                          "formulas": observed.get("formulas"), "scratch": observed.get("scratch_bytes"),
                          "partial": sorted(result.partial), "process_peak_working_set_bytes": working_set(),
                          "allocation_peak_bytes": peak, "traced_analysis_seconds": round(traced, 6),
                          "normal": {field: {"samples": [round(s[field], 6) for s in stats],
                                              "median": round(median(s[field] for s in stats), 6),
                                              "range": [round(min(s[field] for s in stats), 6),
                                                        round(max(s[field] for s in stats), 6)]}
                                     for field in stats[0]},
                          "cprofile_call_self_cumulative": phases(profiler) if profiler else None}),
              flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--v1", type=Path)
    parser.add_argument("--rows", nargs="+", type=int, default=(36, 5000))
    parser.add_argument("--repeats", type=int, default=3, choices=range(1, 6))
    parser.add_argument("--mode", choices=("metadata", "structure", "profile", "architecture"), default="profile")
    args = parser.parse_args()
    with ExitStack() as stack:
        staging = Path(stack.enter_context(TemporaryDirectory(dir=args.output, prefix=".measure-")))
        if args.v1:
            from hashlib import sha256
            if sha256(args.v1.read_bytes()).hexdigest() != "ef0d8d9275188109b096c92609923c1a8319df03fbccd2ffcc74ad2e7cf1ab60":
                parser.error("V1 checksum mismatch")
            baseline = staging / "baseline"
            with ZipFile(args.v1) as archive:
                archive.extractall(baseline)
            sys.path.insert(0, str(baseline))
        bench(args, staging)


if __name__ == "__main__":
    main()
