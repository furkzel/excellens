"""ExcelLens V2 high-performance offline data core (lazy-imported native engines)."""
from importlib import util


def duckdb_available() -> bool:
    """Return True if duckdb is importable without importing it eagerly."""
    return util.find_spec("duckdb") is not None


def polars_available() -> bool:
    """Return True if polars is importable without importing it eagerly."""
    return util.find_spec("polars") is not None


def pyarrow_available() -> bool:
    """Return True if pyarrow is importable without importing it eagerly."""
    return util.find_spec("pyarrow") is not None


def fast_reader_available() -> bool:
    """Return True if experimental fastexcel reader is importable."""
    return util.find_spec("fastexcel") is not None


def v2_core_available() -> bool:
    """Return True when DuckDB, Polars, and PyArrow are all available."""
    return duckdb_available() and polars_available() and pyarrow_available()
