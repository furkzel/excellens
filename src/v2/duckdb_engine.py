"""Hardened offline embedded DuckDB analytical engine adapter."""
from pathlib import Path
import re
from typing import Any

from src.exporter import quote_ident, safe_sql_name
from src.security import AuditError, local_path

IDENT_SAFE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


def duckdb_sql_type(spec: dict[str, object]) -> str:
    """Map an analytical column policy spec to an exact DuckDB SQL type (never DOUBLE)."""
    pol = spec["type_policy"]
    if pol == "exact_integer":
        return "BIGINT"
    if pol == "boolean_integer":
        return "TINYINT"
    if pol == "scaled_integer_with_text":
        # Scaled integer column uses BIGINT; text column preserves raw decimal string
        return "VARCHAR"
    if pol == "exact_decimal_text":
        prec = int(spec.get("decimal_precision") or 0)
        scale = int(spec.get("decimal_scale") or 0)
        if 1 <= prec <= 38 and 0 <= scale <= 18 and scale <= prec:
            return f"DECIMAL({prec}, {scale})"
        return "VARCHAR"
    return "VARCHAR"


class DuckDBEngine:
    """Embedded, configuration-locked offline DuckDB engine with zero external access."""

    def __init__(
        self,
        db_path: Path | str = ":memory:",
        *,
        threads: int = 4,
        memory_limit_mb: int = 512,
        temp_directory: Path | None = None,
        max_temp_mb: int = 2048,
        read_only: bool = False,
    ) -> None:
        import duckdb

        if db_path != ":memory:":
            p = Path(db_path)
            local_path(p)
            target = str(p)
        else:
            target = ":memory:"

        self.db_path = db_path
        self.read_only = read_only
        self.conn = duckdb.connect(target, read_only=read_only)
        try:
            self._harden_session(threads, memory_limit_mb, temp_directory, max_temp_mb)
        except Exception:
            self.conn.close()
            raise

    def _harden_session(
        self,
        threads: int,
        memory_limit_mb: int,
        temp_directory: Path | None,
        max_temp_mb: int,
    ) -> None:
        # Order matters in DuckDB 2.0.1: configure resources/temp BEFORE locking external access.
        self.conn.execute("SET autoinstall_known_extensions = false")
        self.conn.execute("SET autoload_known_extensions = false")
        self.conn.execute("SET allow_unsigned_extensions = false")
        self.conn.execute(f"SET threads = {max(1, min(16, int(threads)))}")
        self.conn.execute(f"SET memory_limit = '{max(64, int(memory_limit_mb))}MB'")
        if temp_directory is not None and not self.read_only:
            local_path(temp_directory)
            temp_directory.mkdir(parents=True, exist_ok=True)
            escaped_dir = temp_directory.resolve().as_posix().replace("'", "''")
            self.conn.execute(f"SET temp_directory = '{escaped_dir}'")
            self.conn.execute(f"SET max_temp_directory_size = '{max(64, int(max_temp_mb))}MB'")
        elif not self.read_only:
            # Fail-closed zero disk spill when temporary storage is not explicitly authorized
            self.conn.execute("SET temp_directory = ''")
            self.conn.execute("SET max_temp_directory_size = '0B'")
        self.conn.execute("SET enable_external_access = false")
        self.conn.execute("SET lock_configuration = true")

    def __enter__(self) -> "DuckDBEngine":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        if self.conn is not None:
            try:
                self.conn.close()
            finally:
                self.conn = None

    def interrupt(self) -> None:
        """Cooperatively interrupt an in-flight DuckDB query."""
        if self.conn is not None:
            self.conn.interrupt()

    def create_typed_table(
        self,
        table_name: str,
        columns: list[tuple[str, str]],
    ) -> str:
        if self.read_only:
            raise AuditError("export_storage", 5)
        q_tbl = quote_ident(table_name)
        col_ddl = ", ".join(f"{quote_ident(col)} {sql_type}" for col, sql_type in columns)
        ddl = f"CREATE TABLE {q_tbl} ({col_ddl})"
        self.conn.execute(ddl)
        return ddl

    def insert_polars(self, table_name: str, df: Any) -> int:
        """Bulk-insert a Polars DataFrame into an existing DuckDB table via Arrow registration."""
        if self.read_only:
            raise AuditError("export_storage", 5)
        reg = "_el_batch_reg"
        self.conn.register(reg, df)
        try:
            q_tbl = quote_ident(table_name)
            cols = ", ".join(quote_ident(c) for c in df.columns)
            self.conn.execute(f"INSERT INTO {q_tbl} ({cols}) SELECT {cols} FROM {reg}")
            return df.height
        finally:
            self.conn.unregister(reg)

    def create_table_from_polars(
        self,
        table_name: str,
        df: Any,
        col_types: dict[str, str] | None = None,
    ) -> str:
        """Create a typed DuckDB table and bulk-load a Polars DataFrame."""
        specs: list[tuple[str, str]] = []
        for col in df.columns:
            dtype_str = str(df.schema[col])
            if col_types and col in col_types:
                sql_t = col_types[col]
            elif dtype_str in ("Int64", "Int32"):
                sql_t = "BIGINT"
            elif dtype_str in ("Int8", "Boolean"):
                sql_t = "TINYINT"
            else:
                sql_t = "VARCHAR"
            specs.append((col, sql_t))
        ddl = self.create_typed_table(table_name, specs)
        self.insert_polars(table_name, df)
        return ddl

    def exact_row_count(self, table_name: str) -> int:
        q_tbl = quote_ident(table_name)
        return int(self.conn.execute(f"SELECT COUNT(*) FROM {q_tbl}").fetchone()[0])

    def profile_table(self, table_name: str, columns: list[str] | None = None) -> dict[str, object]:
        """Compute exact row, NULL, distinct, and duplicate counts in DuckDB."""
        q_tbl = quote_ident(table_name)
        total_rows = self.exact_row_count(table_name)
        cols = columns or [row[0] for row in self.schema_introspection(table_name)]
        col_stats: dict[str, dict[str, int]] = {}
        if cols and total_rows > 0:
            exprs = []
            for c in cols:
                qc = quote_ident(c)
                exprs.append(f"COUNT({qc})")
                exprs.append(f"COUNT(DISTINCT {qc})")
            row = self.conn.execute(f"SELECT {', '.join(exprs)} FROM {q_tbl}").fetchone()
            for idx, c in enumerate(cols):
                nonnull = int(row[2 * idx])
                distinct = int(row[2 * idx + 1])
                col_stats[c] = {
                    "nonnull_count": nonnull,
                    "null_count": total_rows - nonnull,
                    "distinct_count": distinct,
                }
            # Exact duplicate rows across the specified columns
            col_list = ", ".join(quote_ident(c) for c in cols)
            distinct_rows = int(
                self.conn.execute(f"SELECT COUNT(*) FROM (SELECT DISTINCT {col_list} FROM {q_tbl})").fetchone()[0]
            )
            duplicate_rows = total_rows - distinct_rows
        else:
            for c in cols:
                col_stats[c] = {"nonnull_count": 0, "null_count": total_rows, "distinct_count": 0}
            duplicate_rows = 0
        return {
            "table_name": table_name,
            "row_count": total_rows,
            "duplicate_rows": duplicate_rows,
            "columns": col_stats,
        }

    def grouped_aggregation(
        self,
        table_name: str,
        group_cols: list[str],
        agg_col: str,
        agg_func: str = "SUM",
        limit: int = 1000,
    ) -> list[tuple[Any, ...]]:
        """Execute an internal controlled GROUP BY query."""
        allowed_aggs = {"SUM", "COUNT", "MIN", "MAX"}
        fn = agg_func.upper()
        if fn not in allowed_aggs:
            raise AuditError("invalid_plan_operation")
        q_tbl = quote_ident(table_name)
        q_groups = [quote_ident(c) for c in group_cols]
        q_agg = quote_ident(agg_col)
        group_sel = ", ".join(q_groups)
        sql = (
            f"SELECT {group_sel}, COUNT(*) AS _cnt, {fn}({q_agg}) AS _agg "
            f"FROM {q_tbl} GROUP BY {group_sel} ORDER BY {group_sel} LIMIT {int(limit)}"
        )
        return self.conn.execute(sql).fetchall()

    def schema_introspection(self, table_name: str) -> list[tuple[str, str]]:
        """Return [(column_name, sql_type), ...] for a table."""
        rows = self.conn.execute(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_name = ? ORDER BY ordinal_position",
            [table_name],
        ).fetchall()
        return [(str(r[0]), str(r[1])) for r in rows]

    def query_readonly(self, sql: str, params: list[Any] | None = None) -> list[tuple[Any, ...]]:
        """Execute an internal controlled SELECT query only."""
        stripped = sql.lstrip().upper()
        if not (stripped.startswith("SELECT ") or stripped.startswith("WITH ")):
            raise AuditError("invalid_plan_operation")
        if params:
            return self.conn.execute(sql, params).fetchall()
        return self.conn.execute(sql).fetchall()

    def export_parquet(self, table_name: str, output_path: Path) -> Path:
        """Export a DuckDB table to Parquet safely via Polars/PyArrow while keeping DuckDB external access disabled."""
        import polars as pl

        local_path(output_path)
        if output_path.exists():
            raise AuditError("output_collision", 5)
        q_tbl = quote_ident(table_name)
        cur = self.conn.cursor()
        try:
            arrow_tbl = cur.sql(f"SELECT * FROM {q_tbl}").to_arrow_table()
        finally:
            cur.close()
        df = pl.from_arrow(arrow_tbl)
        df.write_parquet(output_path)
        return output_path

    def commit(self) -> None:
        if not self.read_only:
            self.conn.commit()
