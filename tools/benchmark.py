"""Measure deterministic synthetic streaming analysis in an explicitly chosen folder."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from zipfile import ZipFile
import json
import tracemalloc

from examples.generate_samples import write_sample
from src.analyzer import analyze
from src.models import Limits, Policy
from src.security import DefusedXMLParser, digest, local_path


def measure(directory, count):
    limits = Limits()
    with TemporaryDirectory(dir=directory, prefix=".benchmark-") as name:
        fixture = Path(name) / "synthetic.xlsx"
        start = perf_counter()
        write_sample(fixture, count)
        generation = perf_counter() - start
        with ZipFile(fixture) as archive:
            expanded = sum(info.file_size for info in archive.infolist())
        known = {"requested_body_rows": count, "compressed_bytes": fixture.stat().st_size,
                 "declared_expanded_bytes": expanded, "generation_seconds": round(generation, 3)}
        tracemalloc.start()
        start = perf_counter()
        try:
            with fixture.open("rb") as source:
                first = digest(source, limits.archive_bytes)
                result = analyze(source, Policy("profile"), limits)
                integrity = first == digest(source, limits.archive_bytes)
            elapsed = perf_counter() - start
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        if not integrity:
            raise RuntimeError("Synthetic source digests differ")
        selected = {m.label: m.value for section in ("Summary", "Audit Limits")
                    for m in result.rows[section]}
        return {**known, "audit_and_hash_seconds": round(elapsed, 3),
                "tracemalloc_peak_bytes": peak, "scanned_rows": selected.get("scanned_rows"),
                "scanned_cells": selected.get("scanned_cells"),
                "zip_read_bytes": selected["read_bytes"], "scratch_data_bytes": selected.get("scratch_bytes"),
                "partial_reasons": sorted(result.partial), "source_sha256_verified": integrity}


def main():
    parser = argparse.ArgumentParser(description="Sentetik, çevrimdışı ExcelLens performans ölçümü")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--rows", nargs="+", default=(36, 15_000, 60_000), type=int)
    args = parser.parse_args()
    if not args.output.is_dir():
        parser.error("Mevcut onaylı lokal dizin gerekli.")
    local_path(args.output)
    if any(not 1 <= n <= 1_048_575 for n in args.rows):
        parser.error("Satır sayısı 1–1.048.575 aralığında olmalı.")
    if DefusedXMLParser is None:
        parser.exit(3, "Performans ölçümü için defusedxml gerekli.\n")
    print(json.dumps({"metric": "Python allocations from tracemalloc, not total process RSS",
                      "500_mb": "NOT VALIDATED AT 500 MB"}, ensure_ascii=True), flush=True)
    for n in args.rows:
        print(json.dumps(measure(args.output, n), ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
