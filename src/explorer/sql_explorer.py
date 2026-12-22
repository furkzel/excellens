"""Hardened, read-only local SQL Explorer for SQLite and optional DuckDB."""
from __future__ import annotations

import csv
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any
import uuid

from src.security import AuditError, local_path
from src.storage import network_output

from .export import _escape_csv_cell, _sanitize_name, duckdb_available
from .session import RegionDataset

_ALLOWED_READONLY_PREFIXES = ("select", "with", "explain", "pragma", "describe", "show")
_ALLOWED_PRAGMAS = frozenset({"table_info", "table_list", "table_xinfo", "index_list"})
_DUCKDB_MUTATING_RE = re.compile(
    r"\b(?:insert|update|delete|drop|alter|create|copy|attach|detach|export|import|call|load|install|merge|truncate|replace|vacuum)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class SqlSchemaTable:
    """Table schema metadata shown in SQL Explorer."""

    name: str
    columns: tuple[tuple[str, str], ...]
    row_count: int | None = None


@dataclass(frozen=True, slots=True)
class SqlQueryResult:
    """Bounded read-only SQL query execution result."""

    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]
    total_returned: int
    truncated: bool
    elapsed_ms: float
    engine: str
    warning: str = ""


def _readonly_sqlite_authorizer(action: int, arg1: str | None, arg2: str | None, dbname: str | None, source: str | None) -> int:
    """Strict SQLite authorizer blocking writes, ATTACH, DDL, transactions, and unsafe PRAGMAs."""
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA:
        p_name = (arg1 or "").strip().lower()
        if p_name in _ALLOWED_PRAGMAS and not arg2:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_DENY


def _prepare_sqlite_datasets(conn: sqlite3.Connection, datasets: dict[str, RegionDataset]) -> list[SqlSchemaTable]:
    schema_tables: list[SqlSchemaTable] = []
    used_tables: set[str] = set()
    for idx, (raw_name, ds) in enumerate(datasets.items(), start=1):
        tbl = _sanitize_name(raw_name, f"table_{idx}")
        while tbl.lower() in used_tables:
            tbl = f"{tbl}_{idx}"
        used_tables.add(tbl.lower())

        used_cols: set[str] = set()
        col_names: list[str] = []
        col_defs: list[str] = []
        for c_i, h in enumerate(ds.headers, start=1):
            cn = _sanitize_name(h, f"col_{c_i}")
            while cn.lower() in used_cols:
                cn = f"{cn}_{c_i}"
            used_cols.add(cn.lower())
            col_names.append(cn)
            col_defs.append(f'"{cn}" TEXT')
        if not col_defs:
            continue
        conn.execute(f'CREATE TABLE "{tbl}" ({", ".join(col_defs)})')
        ph = ", ".join(["?"] * len(col_defs))
        ins = f'INSERT INTO "{tbl}" VALUES ({ph})'
        batch = [[c.display if c.value_state != "empty" else None for c in r] for r in ds.rows]
        if batch:
            conn.executemany(ins, batch)
        schema_tables.append(SqlSchemaTable(name=tbl, columns=tuple((cn, "TEXT") for cn in col_names), row_count=len(ds.rows)))
    conn.commit()
    return schema_tables


def inspect_sql_schema(
    *,
    engine: str = "sqlite",
    datasets: dict[str, RegionDataset] | None = None,
    db_path: Path | None = None,
) -> list[SqlSchemaTable]:
    """Inspect available tables and columns without running arbitrary queries."""
    if db_path is not None:
        local_path(db_path)
        if engine == "duckdb":
            if not duckdb_available():
                raise ImportError("duckdb is not installed")
            from src.v2.duckdb_engine import DuckDBEngine

            with DuckDBEngine(db_path, read_only=True) as ddb:
                tbls = [r[0] for r in ddb.conn.execute("SHOW TABLES").fetchall()]
                out: list[SqlSchemaTable] = []
                for t in tbls[:100]:
                    cols = tuple((str(r[0]), str(r[1])) for r in ddb.conn.execute(f'DESCRIBE "{t}"').fetchall())
                    cnt = int(ddb.conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0])
                    out.append(SqlSchemaTable(name=str(t), columns=cols, row_count=cnt))
                return out

        uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            conn.set_authorizer(_readonly_sqlite_authorizer)
            tbls = [
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
            ]
            out = []
            for t in tbls[:100]:
                info = conn.execute(f'PRAGMA table_info("{t}")').fetchall()
                cols = tuple((str(r[1]), str(r[2] or "TEXT")) for r in info)
                cnt = int(conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0])
                out.append(SqlSchemaTable(name=str(t), columns=cols, row_count=cnt))
            return out
        finally:
            conn.close()

    if datasets:
        out = []
        used: set[str] = set()
        for idx, (raw_name, ds) in enumerate(datasets.items(), start=1):
            tbl = _sanitize_name(raw_name, f"table_{idx}")
            while tbl.lower() in used:
                tbl = f"{tbl}_{idx}"
            used.add(tbl.lower())
            used_c: set[str] = set()
            cols_t: list[tuple[str, str]] = []
            for c_i, h in enumerate(ds.headers, start=1):
                cn = _sanitize_name(h, f"col_{c_i}")
                while cn.lower() in used_c:
                    cn = f"{cn}_{c_i}"
                used_c.add(cn.lower())
                cols_t.append((cn, "TEXT"))
            out.append(SqlSchemaTable(name=tbl, columns=tuple(cols_t), row_count=len(ds.rows)))
        return out
    return []


def build_example_queries(tables: list[SqlSchemaTable]) -> list[tuple[str, str]]:
    """Return safe, concise read-only SELECT starter queries."""
    if not tables:
        return [("Tables", "SELECT name FROM sqlite_master WHERE type='table';")]
    t0 = tables[0]
    c0 = t0.columns[0][0] if t0.columns else "*"
    examples = [
        ("Preview 100", f'SELECT * FROM "{t0.name}" LIMIT 100;'),
        ("Row Count", f'SELECT COUNT(*) AS row_count FROM "{t0.name}";'),
        ("Group Count", f'SELECT "{c0}", COUNT(*) AS cnt FROM "{t0.name}" GROUP BY "{c0}" ORDER BY cnt DESC LIMIT 50;'),
    ]
    return examples


def _validate_single_readonly_statement(sql: str) -> str:
    cleaned = sql.strip()
    # Strip leading SQL line comments cleanly before checking prefix
    lines = [ln for ln in cleaned.splitlines() if not ln.strip().startswith("--")]
    body = "\n".join(lines).strip()
    if not body:
        raise ValueError("SQL query is empty.")
    # Disallow multi-statement injection separated by semicolons
    stripped_semi = body.rstrip(";").strip()
    if ";" in stripped_semi:
        raise ValueError("Multiple SQL statements are not permitted in the read-only SQL Explorer.")
    first_tok = re.split(r"\s+", stripped_semi, maxsplit=1)[0].lower()
    if first_tok not in _ALLOWED_READONLY_PREFIXES:
        raise PermissionError(f"Statement '{first_tok.upper()}' is blocked; only read-only SELECT queries are permitted.")
    return stripped_semi


def execute_readonly_sql(
    *,
    engine: str = "sqlite",
    sql: str,
    datasets: dict[str, RegionDataset] | None = None,
    db_path: Path | None = None,
    max_rows: int = 5_000,
    timeout_sec: float = 10.0,
    cancel_event: threading.Event | None = None,
) -> SqlQueryResult:
    """Execute a single read-only SQL query with authorizer/config lockdown, timeout, and row caps."""
    stmt = _validate_single_readonly_statement(sql)
    eng = engine.lower()
    if eng not in ("sqlite", "duckdb"):
        raise ValueError(f"Unsupported SQL engine: {engine}")
    if eng == "duckdb" and not duckdb_available():
        raise ImportError("duckdb is not installed")
    if db_path is None and not datasets:
        raise ValueError("No datasets or database file provided to SQL Explorer.")

    t0 = time.monotonic()
    deadline = t0 + max(1.0, float(timeout_sec))

    if eng == "sqlite":
        if db_path is not None:
            local_path(db_path)
            uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        else:
            conn = sqlite3.connect(":memory:", check_same_thread=False)
            _prepare_sqlite_datasets(conn, datasets or {})

        try:
            conn.set_authorizer(_readonly_sqlite_authorizer)

            def _progress() -> int:
                if (cancel_event and cancel_event.is_set()) or time.monotonic() > deadline:
                    return 1
                return 0

            conn.set_progress_handler(_progress, 10_000)
            cur = conn.execute(stmt)
            cols = tuple(d[0] for d in (cur.description or ()))
            fetched = cur.fetchmany(max_rows + 1)
            trunc = len(fetched) > max_rows
            rows = tuple(tuple(r) for r in fetched[:max_rows])
            elapsed = (time.monotonic() - t0) * 1000.0
            warn = f"Result truncated to {max_rows:,} rows." if trunc else ""
            return SqlQueryResult(
                columns=cols,
                rows=rows,
                total_returned=len(rows),
                truncated=trunc,
                elapsed_ms=round(elapsed, 2),
                engine="sqlite",
                warning=warn,
            )
        except sqlite3.OperationalError as exc:
            msg = str(exc)
            if "not authorized" in msg.lower():
                raise PermissionError(f"Read-only SQLite authorizer blocked query: {msg}") from exc
            if "interrupted" in msg.lower():
                raise AuditError("cancelled", 130) from exc
            raise
        finally:
            conn.close()

    # DuckDB hardened read-only path
    # Strip quoted literals before checking mutating keywords as defense-in-depth
    unquoted = re.sub(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"", " ", stmt)
    if _DUCKDB_MUTATING_RE.search(unquoted):
        raise PermissionError("Mutating or external-access SQL keywords are blocked in read-only SQL Explorer.")
    from src.v2.duckdb_engine import DuckDBEngine

    if db_path is not None:
        local_path(db_path)
        ddb = DuckDBEngine(db_path, read_only=True, threads=2, memory_limit_mb=256)
    else:
        ddb = DuckDBEngine(":memory:", read_only=False, threads=2, memory_limit_mb=256)
        used: set[str] = set()
        for idx, (raw_name, ds) in enumerate((datasets or {}).items(), start=1):
            tbl = _sanitize_name(raw_name, f"table_{idx}")
            while tbl.lower() in used:
                tbl = f"{tbl}_{idx}"
            used.add(tbl.lower())
            used_c: set[str] = set()
            col_defs: list[str] = []
            for c_i, h in enumerate(ds.headers, start=1):
                cn = _sanitize_name(h, f"col_{c_i}")
                while cn.lower() in used_c:
                    cn = f"{cn}_{c_i}"
                used_c.add(cn.lower())
                col_defs.append(f'"{cn}" VARCHAR')
            if col_defs:
                ddb.conn.execute(f'CREATE TABLE "{tbl}" ({", ".join(col_defs)})')
                ph = ", ".join(["?"] * len(col_defs))
                ins = f'INSERT INTO "{tbl}" VALUES ({ph})'
                rows_data = [[c.display if c.value_state != "empty" else None for c in r] for r in ds.rows]
                if rows_data:
                    ddb.conn.executemany(ins, rows_data)
        # Disallow writes in memory via statement validation + read-only prefix

    stop_watch = threading.Event()

    def _watchdog() -> None:
        while not stop_watch.wait(0.1):
            if (cancel_event and cancel_event.is_set()) or time.monotonic() > deadline:
                ddb.interrupt()
                return

    wd = threading.Thread(target=_watchdog, daemon=True)
    wd.start()
    try:
        cur = ddb.conn.execute(stmt)
        cols = tuple(d[0] for d in (cur.description or ()))
        fetched = cur.fetchmany(max_rows + 1)
        trunc = len(fetched) > max_rows
        rows = tuple(tuple(r) for r in fetched[:max_rows])
        elapsed = (time.monotonic() - t0) * 1000.0
        warn = f"Result truncated to {max_rows:,} rows." if trunc else ""
        return SqlQueryResult(
            columns=cols,
            rows=rows,
            total_returned=len(rows),
            truncated=trunc,
            elapsed_ms=round(elapsed, 2),
            engine="duckdb",
            warning=warn,
        )
    finally:
        stop_watch.set()
        ddb.close()


@network_output()
def export_sql_result_csv(result: SqlQueryResult, destination: Path, *, allow_overwrite: bool = False) -> Path:
    """Export a read-only SQL query result safely to CSV."""
    local_path(destination)
    if destination.exists() and not allow_overwrite:
        raise AuditError("output_collision", 2)
    destination.parent.mkdir(parents=True, exist_ok=True)
    stage = destination.parent / f".excellens_stage_{uuid.uuid4().hex[:10]}.csv.tmp"
    try:
        with stage.open("w", encoding="utf-8-sig", newline="") as fh:
            w = csv.writer(fh)
            w.writerow([_escape_csv_cell(str(c), True) for c in result.columns])
            for row in result.rows:
                w.writerow([_escape_csv_cell("" if v is None else str(v), True) for v in row])
        os.replace(stage, destination)
        return destination
    finally:
        if stage.exists():
            try:
                stage.unlink()
            except OSError:
                pass
