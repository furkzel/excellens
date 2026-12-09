"""High-throughput V2 export engine: single-pass canonical SQLite + DuckDB + Parquet + analytical SQL."""
from collections import Counter
from contextlib import ExitStack, closing
from decimal import Decimal, localcontext
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from typing import Any

from src.contracts import CancellationToken
from src.exporter import (
    Ledger,
    SCHEMA,
    UNSUPPORTED_EXPORT,
    _incomplete_export_reasons,
    analytical_cell_values,
    approved_operations,
    compact,
    connect_output,
    create_model,
    json_file,
    quote_ident,
    safe_sql_name,
    source_rows,
    table_name,
)
from src.extractor import WorkbookReader, decode_date_serial
from src.models import AnalysisResult, Limits, Policy
from src.security import AuditError, Package
from src.v2.duckdb_engine import DuckDBEngine, duckdb_sql_type
from src.v2.ingest import (
    CanonicalBatch,
    IngestionCounters,
    resolve_batch_shared_strings,
    scan_worksheet_single_pass,
)
from src.v2.staging import ColumnPolicyAccumulator


def _canonical_cell_tuple(
    col: int,
    first_col: int,
    kind: str,
    val: object,
    raw_type: str,
    raw_val: str | None,
    style_id: int | None,
    fmt_id: int | None,
    fmt_code: str | None,
    formula: str | None,
    cached: bool,
    f_opts: tuple,
    formula_data: bool,
) -> list[object]:
    if kind in UNSUPPORTED_EXPORT or fmt_id is None:
        raise AuditError("unresolved_export_value")
    if formula is not None and not formula_data:
        raise AuditError("formula_export_permission", 2)
    cell_val = val if kind == "text" else raw_val
    if kind == "blank":
        cell_val = None
    return [
        col - first_col + 1,
        kind,
        cell_val,
        raw_type,
        raw_val,
        style_id,
        fmt_id,
        fmt_code,
        formula,
        cached,
        f_opts,
    ]


def _verify_canonical_sqlite(
    database: sqlite3.Connection,
    expected_digests: dict[str, str],
    expected_rows: dict[str, int],
    selected: list,
) -> dict[str, dict[str, object]]:
    """Verify every SQLite row matches the streamed canonical SHA-256 digest and Ledger summary."""
    from src.intelligence import tokens

    loads = json.loads
    outcome: dict[str, dict[str, object]] = {}
    with localcontext() as ctx:
        ctx.prec = 800
        for region in selected:
            alias = region.alias
            width = region.width
            labels = region.labels
            count_arr = [0] * (width + 1)
            values_arr = [0] * (width + 1)
            blank_arr = [0] * (width + 1)
            stored_formulas = 0
            missing_cache = 0
            units = {
                i + 1 for i, header in enumerate(labels)
                if tokens(header) & tokens("currency unit birim doviz devise")
            }
            quantitative = {
                i + 1 for i, label in enumerate(labels)
                if tokens(label) & tokens("amount actual budget tutar miktar quantity balance value revenue variance")
                and not tokens(label) & tokens("id identity code kod tarih date eur usd currency para")
            }
            units_list = [col in units for col in range(width + 1)]
            quant_list = [col in quantitative for col in range(width + 1)]
            has_units = bool(units)
            has_quant = bool(quantitative)
            unit_values: dict[int, set] = {key: set() for key in units}
            fmt_sets: dict[int, set] = {}
            sums: dict[int, Decimal] = {}

            h = sha256()
            row_cnt = 0
            last_row = region.first - 1
            with closing(source_rows(database, alias)) as cur:
                for row_num, present, payload in cur:
                    if row_num != last_row + 1 or present not in (0, 1):
                        raise AuditError("export_row_mismatch")
                    last_row = row_num
                    h.update(f"{row_num}:{present}:".encode("ascii"))
                    h.update(payload.encode("utf-8"))
                    h.update(b"\n")
                    if present:
                        for column, kind, value, _rt, raw, _st, fmt, code, formula, cache, _opts in loads(payload):
                            count_arr[column] += 1
                            if kind == "blank":
                                blank_arr[column] += 1
                            else:
                                values_arr[column] += 1
                            if formula is not None:
                                stored_formulas += 1
                                if not cache:
                                    missing_cache += 1
                            if has_units and units_list[column] and kind != "blank" and len(unit_values[column]) < 2:
                                unit_values[column].add((kind, value))
                            if has_quant and quant_list[column]:
                                if formula is not None:
                                    fmt_sets.setdefault(column, set()).add(("formula", None, None))
                                elif kind != "blank":
                                    fmt_sets.setdefault(column, set()).add((kind, fmt, code))
                                    if kind == "number":
                                        sums[column] = sums.get(column, Decimal(0)) + Decimal(raw)
                    row_cnt += 1
            if row_cnt != expected_rows[alias] or row_cnt != region.rows or h.hexdigest() != expected_digests[alias]:
                raise AuditError("export_row_mismatch")
            unit_stable = all(
                len(unit_values[col]) == 1 and values_arr[col] == region.rows
                for col in units
            )
            outcome[alias] = {
                "rows": region.rows,
                "columns": width,
                "explicit_cells": sum(count_arr),
                "formula_cache": {"stored_formulas": stored_formulas, "missing_cache": missing_cache}
                if (stored_formulas or missing_cache) else {},
                "columns_reconciled": [
                    {
                        "column": f"C{idx:03}",
                        "nonnull": values_arr[idx],
                        "blank": blank_arr[idx],
                        "absent": region.rows - count_arr[idx],
                        "exact_decimal_total": (
                            str(sums[idx])
                            if unit_stable and idx in sums and len(fmt_sets[idx]) == 1
                            and next(iter(fmt_sets[idx]))[0] == "number"
                            else None
                        ),
                    }
                    for idx in range(1, width + 1)
                ],
                "typed_rows": "exact_match",
                "lineage": "source_row_and_cell_coordinates",
                "multiplicity": "exact_per_source_row",
            }
    if database.execute("PRAGMA quick_check").fetchone() != ("ok",):
        raise AuditError("export_row_mismatch")
    return outcome


def _build_analytical_sqlite_from_canonical(
    stage: Path,
    database: sqlite3.Connection,
    selected: list,
    sheets: dict[str, str],
    date1904: bool,
    operations: tuple,
    by_alias: dict,
    model_db: sqlite3.Connection | None,
    limits: Limits,
    joins: list,
    col_accumulators: dict[str, list[ColumnPolicyAccumulator]],
) -> dict[str, object]:
    """Build verified analytics/analytical.sqlite using O(1)-memory ColumnPolicyAccumulators."""
    from src.exporter import build_analytical_projection

    # Reuse build_analytical_projection's view/model/query generator by delegating when operations exist,
    # or stream directly using pre-accumulated column specs (avoiding abs_ints memory bloat).
    analytics = stage / "analytics"
    analytics.mkdir(exist_ok=True)
    used_tables = {"_analytical_mapping"}
    ddl_statements: list[str] = []
    mapping_tables = []
    example_queries = []
    verified_tables = {}
    with ExitStack() as stack:
        adb = stack.enter_context(closing(connect_output(analytics / "analytical.sqlite", limits)))
        map_ddl = (
            'CREATE TABLE "_analytical_mapping" ('
            '"table_name" TEXT NOT NULL, "source_region" TEXT NOT NULL, '
            '"column_index" INTEGER NOT NULL, "column_name" TEXT NOT NULL, '
            '"scaled_column_name" TEXT, "type_policy" TEXT NOT NULL, '
            '"scale_exponent" INTEGER NOT NULL, "divisor" INTEGER, '
            '"source_header" TEXT NOT NULL, '
            'PRIMARY KEY("table_name", "column_index"))'
        )
        adb.execute(map_ddl)
        ddl_statements.append(map_ddl)
        by_region_sql = {}
        for region in selected:
            base_slug = region.name or f"{sheets[region.sheet]}_{region.alias}"
            tbl_name = safe_sql_name(f"a_{base_slug}", used_tables, f"a_region_{table_name(region.alias)}")
            used_cols = {"_source_region", "_source_row", "_row_present"}
            col_specs = [acc.finalize(used_cols) for acc in col_accumulators[region.alias]]
            col_defs = [
                '"_source_region" TEXT NOT NULL',
                '"_source_row" INTEGER NOT NULL PRIMARY KEY',
                '"_row_present" INTEGER NOT NULL CHECK("_row_present" IN (0, 1))',
            ]
            select_cols = ['"_source_region"', '"_source_row"', '"_row_present"']
            for spec in col_specs:
                qcol = quote_ident(spec["sql_name"])
                if spec["type_policy"] == "exact_integer":
                    col_defs.append(f"{qcol} INTEGER")
                elif spec["type_policy"] == "boolean_integer":
                    col_defs.append(f'{qcol} INTEGER CHECK({qcol} IN (0, 1))')
                else:
                    col_defs.append(f"{qcol} TEXT")
                select_cols.append(qcol)
                if spec["scaled_sql_name"]:
                    qsc = quote_ident(spec["scaled_sql_name"])
                    col_defs.append(f"{qsc} INTEGER")
                    select_cols.append(qsc)
            create_sql = f"CREATE TABLE {quote_ident(tbl_name)} ({', '.join(col_defs)})"
            adb.execute(create_sql)
            ddl_statements.append(create_sql)
            placeholders = ", ".join("?" for _ in select_cols)
            insert_sql = f"INSERT INTO {quote_ident(tbl_name)} VALUES ({placeholders})"
            batch = []
            with closing(source_rows(database, region.alias)) as cursor:
                for row, present, payload in cursor:
                    by_col = {cell[0]: cell for cell in json.loads(payload)}
                    out_row = [region.alias, row, present]
                    for spec in col_specs:
                        out_row.extend(analytical_cell_values(by_col.get(spec["index"]), spec, date1904))
                    batch.append(tuple(out_row))
                    if len(batch) >= 2048:
                        adb.executemany(insert_sql, batch)
                        batch.clear()
                if batch:
                    adb.executemany(insert_sql, batch)
            adb.executemany(
                'INSERT INTO "_analytical_mapping" VALUES (?,?,?,?,?,?,?,?,?)',
                [(tbl_name, region.alias, s["index"], s["sql_name"], s["scaled_sql_name"],
                  s["type_policy"], s["scale_exponent"], s["divisor"], s["source_header"])
                 for s in col_specs],
            )
            # Independent pre-publish verification against canonical SQLite
            row_count = 0
            select_q = f'SELECT {", ".join(select_cols)} FROM {quote_ident(tbl_name)} ORDER BY "_source_row"'
            with (closing(source_rows(database, region.alias)) as orig_cur,
                  closing(adb.execute(select_q)) as ana_cur):
                for (row, present, payload), actual in zip(orig_cur, ana_cur, strict=True):
                    by_col = {cell[0]: cell for cell in json.loads(payload)}
                    expected = [region.alias, row, present]
                    for spec in col_specs:
                        expected.extend(analytical_cell_values(by_col.get(spec["index"]), spec, date1904))
                    if tuple(expected) != actual:
                        raise AuditError("export_row_mismatch")
                    pos = 3
                    for spec in col_specs:
                        if spec["scaled_sql_name"]:
                            raw_txt, scaled_val = actual[pos], actual[pos + 1]
                            if raw_txt is not None:
                                if Decimal(scaled_val) / (Decimal(10) ** spec["scale_exponent"]) != Decimal(raw_txt):
                                    raise AuditError("export_row_mismatch")
                            pos += 2
                        else:
                            pos += 1
                    row_count += 1
            if row_count != region.rows:
                raise AuditError("export_row_mismatch")
            by_region_sql[region.alias] = (tbl_name, col_specs)
            verified_tables[region.alias] = {"table": tbl_name, "rows": row_count, "columns": len(col_specs)}
            mapping_tables.append({
                "table_name": tbl_name,
                "source_region": region.alias,
                "source_sheet": sheets[region.sheet],
                "source_table_name": region.name or None,
                "rows": row_count,
                "columns": col_specs,
            })

        model_analytical = []
        if operations and model_db is not None:
            for op in operations:
                kind = op["op"]
                aliases = op["regions"]
                lead = aliases[0]
                base_tbl, lead_specs = by_region_sql[lead]
                if kind in ("rename", "reorder"):
                    indexes = ([int(item[1:]) for item in op["columns"]] if kind == "reorder"
                               else list(range(1, by_alias[lead].width + 1)))
                    ordered_specs = [lead_specs[i - 1] for i in indexes]
                    proj_cols = ['"_source_region"', '"_source_row"', '"_row_present"']
                    for sp in ordered_specs:
                        proj_cols.append(quote_ident(sp["sql_name"]))
                        if sp["scaled_sql_name"]:
                            proj_cols.append(quote_ident(sp["scaled_sql_name"]))
                    m_name = safe_sql_name(f"m_{base_tbl}_{kind}", used_tables, f"m_{table_name(lead)}")
                    view_sql = f'CREATE VIEW {quote_ident(m_name)} AS SELECT {", ".join(proj_cols)} FROM {quote_ident(base_tbl)}'
                    adb.execute(view_sql)
                    ddl_statements.append(view_sql)
                    cnt = adb.execute(f"SELECT count(*) FROM {quote_ident(m_name)}").fetchone()[0]
                    if cnt != by_alias[lead].rows:
                        raise AuditError("export_row_mismatch")
                    model_analytical.append({"name": m_name, "operation": kind, "rows": cnt})
                elif kind == "append":
                    right_tbl, right_specs = by_region_sql[aliases[1]]
                    if [s["type_policy"] for s in lead_specs] != [s["type_policy"] for s in right_specs]:
                        common_cols = ['"_source_region"', '"_source_row"', '"_row_present"']
                        left_exprs = list(common_cols)
                        right_exprs = list(common_cols)
                        for sl, sr in zip(lead_specs, right_specs, strict=True):
                            ql, qr = quote_ident(sl["sql_name"]), quote_ident(sr["sql_name"])
                            left_exprs.append(f"CAST({ql} AS TEXT) AS {ql}" if sl["type_policy"] != sr["type_policy"] else ql)
                            right_exprs.append(f"CAST({qr} AS TEXT) AS {ql}" if sl["type_policy"] != sr["type_policy"] else f"{qr} AS {ql}")
                    else:
                        left_exprs = ['"_source_region"', '"_source_row"', '"_row_present"']
                        right_exprs = ['"_source_region"', '"_source_row"', '"_row_present"']
                        for sl, sr in zip(lead_specs, right_specs, strict=True):
                            ql, qr = quote_ident(sl["sql_name"]), quote_ident(sr["sql_name"])
                            left_exprs.append(ql)
                            right_exprs.append(f"{qr} AS {ql}")
                            if sl["scaled_sql_name"] and sr["scaled_sql_name"] and sl["scale_exponent"] == sr["scale_exponent"]:
                                qsl, qsr = quote_ident(sl["scaled_sql_name"]), quote_ident(sr["scaled_sql_name"])
                                left_exprs.append(qsl)
                                right_exprs.append(f"{qsr} AS {qsl}")
                    m_name = safe_sql_name(f"m_{base_tbl}_appended", used_tables, f"m_{table_name(lead)}_appended")
                    view_sql = (
                        f'CREATE VIEW {quote_ident(m_name)} AS '
                        f'SELECT {", ".join(left_exprs)} FROM {quote_ident(base_tbl)} '
                        f'UNION ALL '
                        f'SELECT {", ".join(right_exprs)} FROM {quote_ident(right_tbl)}'
                    )
                    adb.execute(view_sql)
                    ddl_statements.append(view_sql)
                    cnt = adb.execute(f"SELECT count(*) FROM {quote_ident(m_name)}").fetchone()[0]
                    if cnt != by_alias[lead].rows + by_alias[aliases[1]].rows:
                        raise AuditError("export_row_mismatch")
                    model_analytical.append({"name": m_name, "operation": kind, "rows": cnt})
                elif kind == "decompose":
                    det_idx, dep_idx = (int(item[1:]) for item in op["columns"])
                    det_spec = lead_specs[det_idx - 1]
                    dep_spec = lead_specs[dep_idx - 1]
                    base_cols = ['"_source_region"', '"_source_row"', '"_row_present"']
                    for sp in lead_specs:
                        if sp["index"] != dep_idx:
                            base_cols.append(quote_ident(sp["sql_name"]))
                            if sp["scaled_sql_name"]:
                                base_cols.append(quote_ident(sp["scaled_sql_name"]))
                    dim_cols = [quote_ident(det_spec["sql_name"])]
                    if det_spec["scaled_sql_name"]:
                        dim_cols.append(quote_ident(det_spec["scaled_sql_name"]))
                    dim_cols.append(quote_ident(dep_spec["sql_name"]))
                    if dep_spec["scaled_sql_name"]:
                        dim_cols.append(quote_ident(dep_spec["scaled_sql_name"]))
                    m_base = safe_sql_name(f"m_{base_tbl}_base", used_tables, f"m_{table_name(lead)}_base")
                    m_dim = safe_sql_name(f"m_{base_tbl}_dim", used_tables, f"m_{table_name(lead)}_dim")
                    v_base = f'CREATE VIEW {quote_ident(m_base)} AS SELECT {", ".join(base_cols)} FROM {quote_ident(base_tbl)}'
                    v_dim = f'CREATE VIEW {quote_ident(m_dim)} AS SELECT DISTINCT {", ".join(dim_cols)} FROM {quote_ident(base_tbl)}'
                    adb.execute(v_base)
                    adb.execute(v_dim)
                    ddl_statements.extend((v_base, v_dim))
                    qdet = quote_ident(det_spec["sql_name"])
                    rejoined = adb.execute(
                        f'SELECT count(*) FROM {quote_ident(m_base)} b '
                        f'JOIN {quote_ident(m_dim)} d ON b.{qdet} = d.{qdet}'
                    ).fetchone()[0]
                    if rejoined != by_alias[lead].rows:
                        raise AuditError("lossless_join")
                    model_analytical.append({"name": m_base, "dim": m_dim, "operation": kind, "rows": rejoined})

        adb.commit()
        if adb.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise AuditError("export_row_mismatch")

    for region in selected:
        tbl_name, col_specs = by_region_sql[region.alias]
        qtbl = quote_ident(tbl_name)
        preview_cols = ", ".join(quote_ident(s["sql_name"]) for s in col_specs[:5])
        example_queries.append(
            f"-- Preview rows for {region.alias}\n"
            f'SELECT "_source_row", "_row_present", {preview_cols} FROM {qtbl} WHERE "_row_present" = 1 LIMIT 20;'
        )

    (analytics / "schema.sql").write_text(";\n".join(ddl_statements) + ";\n", encoding="utf-8")
    json_file(analytics / "analytical_mapping.json", {
        "schema": SCHEMA,
        "authoritative_canonical_layer": "extracted/tables.sqlite",
        "date_system": 1904 if date1904 else 1900,
        "tables": mapping_tables,
        "models": model_analytical,
    })
    (analytics / "example_queries.sql").write_text("\n\n".join(example_queries) + "\n", encoding="utf-8")
    return {"status": "verified", "tables": verified_tables, "models": model_analytical}


def _build_duckdb_and_parquet_export(
    stage: Path,
    database: sqlite3.Connection,
    selected: list,
    sheets: dict[str, str],
    date1904: bool,
    limits: Limits,
    col_accumulators: dict[str, list[ColumnPolicyAccumulator]],
    validation: dict[str, dict[str, object]],
    export_duckdb: bool,
    export_parquet: bool,
    threads: int = 4,
    memory_limit_mb: int = 512,
    cancellation: CancellationToken | None = None,
) -> dict[str, object]:
    """Export authorized typed tables to hardened DuckDB and/or Parquet with independent verification."""
    import polars as pl

    analytics = stage / "analytics"
    analytics.mkdir(exist_ok=True)
    duck_path = analytics / "analytical.duckdb"
    tmp_dir = stage / ".ducktmp"
    tmp_dir.mkdir(exist_ok=True)
    used_tables = {"_analytical_mapping"}
    duck_tables: dict[str, dict[str, object]] = {}
    parquet_files: list[str] = []

    with DuckDBEngine(
        duck_path if export_duckdb else ":memory:",
        threads=threads,
        memory_limit_mb=memory_limit_mb,
        temp_directory=tmp_dir,
        max_temp_mb=max(256, limits.export_bytes // (1024 * 1024)),
        read_only=False,
    ) as engine:
        for region in selected:
            if cancellation is not None:
                cancellation.check()
            base_slug = region.name or f"{sheets[region.sheet]}_{region.alias}"
            tbl_name = safe_sql_name(f"d_{base_slug}", used_tables, f"d_region_{table_name(region.alias)}")
            used_cols = {"_source_region", "_source_row", "_row_present"}
            col_specs = [acc.finalize(used_cols) for acc in col_accumulators[region.alias]]

            col_defs = [
                ("_source_region", "VARCHAR"),
                ("_source_row", "BIGINT PRIMARY KEY"),
                ("_row_present", "TINYINT"),
            ]
            polars_cols = ["_source_region", "_source_row", "_row_present"]
            polars_dtypes: dict[str, Any] = {
                "_source_region": pl.String,
                "_source_row": pl.Int64,
                "_row_present": pl.Int8,
            }
            for spec in col_specs:
                sql_name = str(spec["sql_name"])
                pol = spec["type_policy"]
                col_defs.append((sql_name, duckdb_sql_type(spec)))
                polars_cols.append(sql_name)
                if pol == "exact_integer":
                    polars_dtypes[sql_name] = pl.Int64
                elif pol == "boolean_integer":
                    polars_dtypes[sql_name] = pl.Int8
                else:
                    polars_dtypes[sql_name] = pl.String
                if spec["scaled_sql_name"]:
                    sc_name = str(spec["scaled_sql_name"])
                    col_defs.append((sc_name, "BIGINT"))
                    polars_cols.append(sc_name)
                    polars_dtypes[sc_name] = pl.Int64

            engine.create_typed_table(tbl_name, col_defs)

            buf: dict[str, list[object]] = {c: [] for c in polars_cols}
            with closing(source_rows(database, region.alias)) as cursor:
                for row_num, present, payload in cursor:
                    if cancellation is not None:
                        cancellation.check()
                    by_col = {cell[0]: cell for cell in json.loads(payload)}
                    buf["_source_region"].append(region.alias)
                    buf["_source_row"].append(row_num)
                    buf["_row_present"].append(present)
                    for spec in col_specs:
                        vals = analytical_cell_values(by_col.get(spec["index"]), spec, date1904)
                        buf[str(spec["sql_name"])].append(vals[0])
                        if spec["scaled_sql_name"]:
                            buf[str(spec["scaled_sql_name"])].append(vals[1])
                    if len(buf["_source_row"]) >= 8192:
                        df = pl.DataFrame(buf, schema=polars_dtypes)
                        engine.insert_polars(tbl_name, df)
                        for lst in buf.values():
                            lst.clear()
                if buf["_source_row"]:
                    df = pl.DataFrame(buf, schema=polars_dtypes)
                    engine.insert_polars(tbl_name, df)

            # Independent verification against canonical SQLite & Ledger
            observed_rows = engine.exact_row_count(tbl_name)
            if observed_rows != region.rows:
                raise AuditError("export_row_mismatch")
            qtbl = quote_ident(tbl_name)
            col_rec = validation[region.alias]["columns_reconciled"]
            for spec in col_specs:
                c_idx = int(spec["index"]) - 1
                expected_nonnull = col_rec[c_idx]["nonnull"]
                expected_total = col_rec[c_idx]["exact_decimal_total"]
                qc = quote_ident(str(spec["sql_name"]))
                if spec["type_policy"] == "exact_integer" or spec["type_policy"] == "scaled_integer_with_text":
                    nonnull_obs = int(engine.conn.execute(f"SELECT COUNT({qc}) FROM {qtbl}").fetchone()[0])
                    if nonnull_obs != expected_nonnull:
                        raise AuditError("export_row_mismatch")
                if expected_total is not None:
                    if spec["type_policy"] == "exact_integer":
                        got_sum = engine.conn.execute(f"SELECT COALESCE(SUM({qc}), 0) FROM {qtbl}").fetchone()[0]
                        if Decimal(str(got_sum)) != Decimal(expected_total):
                            raise AuditError("export_row_mismatch")
                    elif spec["scaled_sql_name"]:
                        qsc = quote_ident(str(spec["scaled_sql_name"]))
                        got_scaled = engine.conn.execute(f"SELECT COALESCE(SUM({qsc}), 0) FROM {qtbl}").fetchone()[0]
                        if Decimal(str(got_scaled)) / (Decimal(10) ** int(spec["scale_exponent"])) != Decimal(expected_total):
                            raise AuditError("export_row_mismatch")

            if export_parquet:
                pq_path = analytics / f"{tbl_name}.parquet"
                engine.export_parquet(tbl_name, pq_path)
                parquet_files.append(f"analytics/{tbl_name}.parquet")

            duck_tables[region.alias] = {
                "table": tbl_name,
                "rows": observed_rows,
                "columns": len(col_specs),
                "schema": engine.schema_introspection(tbl_name),
            }
        engine.commit()

    # Clean up DuckDB temp scratch inside stage before sealing manifest.json
    if tmp_dir.exists():
        import shutil
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return {
        "status": "verified",
        "duckdb_file": "analytics/analytical.duckdb" if export_duckdb else None,
        "parquet_files": parquet_files,
        "tables": duck_tables,
    }


_CLEAR_CHECK_RE = re.compile(rb"protection|hidden|<!", re.I)


def extract_v2(
    stage: Path,
    stream,
    policy: Policy,
    limits: Limits,
    result: AnalysisResult,
    source_hash: str,
    chosen: list[str],
    plan: Path | None,
    formula_data: bool,
    *,
    analytical_sql: bool = False,
    export_duckdb: bool = False,
    export_parquet: bool = False,
    threads: int = 4,
    memory_limit_mb: int = 512,
    cancellation: CancellationToken | None = None,
    staging_session: Any = None,
    model_sqlite: bool = False,
) -> None:
    """Single-pass high-throughput canonical extraction and verified analytical export."""
    selected = [r for r in result.regions if (r.alias in chosen if chosen else r.resolved and r.rows)]
    if (
        not selected
        or (chosen and {r.alias for r in selected} != set(chosen))
        or result.export_blocks
        or "cell_budget" in result.partial
    ):
        raise AuditError("incomplete_export", details=_incomplete_export_reasons(result, selected, chosen))
    if any(not region.resolved or not region.rows or "uninterpreted_value" in region.flags for region in selected):
        raise AuditError("incomplete_export", details=_incomplete_export_reasons(result, selected, chosen))
    if any(region.formula_count for region in selected) and not formula_data:
        raise AuditError("formula_export_permission", 2)
    if sum(region.rows for region in selected) > limits.export_rows:
        raise AuditError("export_row_budget")
    by_alias = {region.alias: region for region in selected}
    operations = ()
    validated_plan_v2 = None
    if plan is not None:
        from src.exporter import strict_json
        peek = strict_json(plan, "invalid_plan")
        if isinstance(peek, dict) and peek.get("schema") == 2:
            from src.v2.model_builder import validate_plan_v2
            validated_plan_v2 = validate_plan_v2(plan, result, source_hash, selected, formula_data=formula_data)
        else:
            operations = approved_operations(plan, result, source_hash, by_alias)
    docs = stage / "documentation"
    files = stage / "extracted"
    docs.mkdir()
    files.mkdir()
    local_result = AnalysisResult(policy.mode, limits)

    try:
        with ExitStack() as stack:
            stream.seek(0)
            package = stack.enter_context(Package(stream, limits))
            reader = WorkbookReader(package, policy, local_result, stack)
            reader.content_types()
            root_rels = reader.relationships("")
            roots = [r.target for r in root_rels.values() if r.kind == "officeDocument"]
            if len(roots) != 1 or reader.parts.get(roots[0]) != "workbook":
                raise AuditError("unsupported_workbook", 2)
            reader.workbook = roots[0]
            reader.workbook_rels = reader.relationships(reader.workbook)
            # Load workbook sheet metadata + styles + strings (scoped if needed)
            from src.extractor import local as xml_local, relation_id, VISIBILITY, BOOK_FLAGS, integer
            seen_names = set()
            seen_parts = set()
            from src.models import Sheet
            for path, e in reader.spreadsheet(
                reader.workbook, "workbook",
                track=("sheets/sheet", "workbookProtection", "workbookPr"),
            ):
                key = xml_local(path[-1])
                if key == "sheet":
                    name = e.get("name", "")
                    seen_names.add(name.casefold())
                    rel = reader.workbook_rels.get(relation_id(e))
                    target = rel.target if rel else None
                    if target is not None:
                        seen_parts.add(target)
                    st = e.get("state", "visible")
                    reader.sheets.append(Sheet(
                        f"S{len(reader.sheets)+1:03}", name, target,
                        st if st in VISIBILITY else "unknown",
                        kind=rel.kind if rel and rel.kind in ("worksheet", "chartsheet") else "other",
                    ))
                elif key == "workbookProtection":
                    from src.extractor import protection_active
                    reader.workbook_protected |= protection_active(e.attrib, BOOK_FLAGS)
                elif key == "workbookPr":
                    reader.date1904 = e.get("date1904") in ("1", "true")
            reader.load_styles()

            database = stack.enter_context(closing(connect_output(files / "tables.sqlite", limits)))
            database.execute("PRAGMA cache_size=-65536")
            database.execute("PRAGMA synchronous=OFF")
            commands: dict[str, str] = {}
            digests: dict[str, object] = {}
            row_counts: dict[str, int] = {}
            positions: dict[str, int] = {}
            col_accumulators: dict[str, list[ColumnPolicyAccumulator]] = {}
            sql_batches: dict[str, list[tuple[int, int, str]]] = {}

            for region in selected:
                tname = table_name(region.alias)
                database.execute(
                    f'CREATE TABLE "{tname}" (source_row INTEGER PRIMARY KEY, '
                    'row_present INTEGER NOT NULL CHECK(row_present IN (0,1)), cells TEXT NOT NULL)'
                )
                commands[region.alias] = f'INSERT INTO "{tname}" VALUES (?,?,?)'
                digests[region.alias] = sha256()
                row_counts[region.alias] = 0
                positions[region.alias] = region.first
                col_accumulators[region.alias] = [
                    ColumnPolicyAccumulator(i + 1, region.labels[i] if i < len(region.labels) else f"Column {i + 1}")
                    for i in range(region.width)
                ]
                sql_batches[region.alias] = []

            def flush_region_sql(alias: str) -> None:
                batch = sql_batches[alias]
                if batch:
                    database.executemany(commands[alias], batch)
                    batch.clear()

            def emit_row(alias: str, r_num: int, present: int, payload: str) -> None:
                digests[alias].update(f"{r_num}:{present}:".encode("ascii"))
                digests[alias].update(payload.encode("utf-8"))
                digests[alias].update(b"\n")
                row_counts[alias] += 1
                sql_batches[alias].append((r_num, present, payload))
                if len(sql_batches[alias]) >= 2048:
                    flush_region_sql(alias)

            need_accs = bool(analytical_sql or export_duckdb or export_parquet)
            has_sst = bool(reader.linked("sharedStrings", "shared_strings"))
            counters = IngestionCounters()
            restricted_pool = any(s.visibility != "visible" or s.kind not in ("worksheet", "chartsheet") for s in reader.sheets)
            scanned_outputs = {}

            dumps = json.dumps
            style_json_cache: dict[tuple[str, str, int | None, int | None, str | None], tuple[str, str, str]] = {}

            def _get_style_parts(k: str, rt: str, sid: int | None, fid: int | None, fcode: str | None) -> tuple[str, str, str]:
                key = (k, rt, sid, fid, fcode)
                parts = style_json_cache.get(key)
                if parts is None:
                    p1 = f',"{k}","'
                    p2 = f'","{rt}","'
                    p3 = '",' + dumps([sid, fid, fcode, None, False, []], ensure_ascii=False, separators=(",", ":"), allow_nan=False)[1:]
                    parts = (p1, p2, p3)
                    style_json_cache[key] = parts
                return parts

            def stream_batch_to_sqlite(b: CanonicalBatch, sheet_regions: list) -> None:
                b_cols = b.cols
                b_kinds = b.kinds
                b_vals = b.values
                b_rtypes = b.raw_types
                b_rvals = b.raw_values
                b_styles = b.styles
                b_fids = b.format_ids
                b_fcodes = b.format_codes
                b_forms = b.formulas
                b_cflags = b.cached_flags
                b_fopts = b.formula_options
                for r_idx, row_num in enumerate(b.row_numbers):
                    start, end = b.row_slices[r_idx]
                    for region in sheet_regions:
                        expected = positions[region.alias]
                        while expected < row_num and expected <= region.last:
                            emit_row(region.alias, expected, 0, "[]")
                            expected += 1
                        if expected == row_num and expected <= region.last:
                            r_left = region.left
                            r_right = region.right
                            accs = col_accumulators[region.alias]
                            parts = []
                            append_part = parts.append
                            for c_i in range(start, end):
                                col = b_cols[c_i]
                                if r_left <= col <= r_right:
                                    k = b_kinds[c_i]
                                    fid = b_fids[c_i]
                                    if k in UNSUPPORTED_EXPORT or fid is None:
                                        raise AuditError("unresolved_export_value")
                                    form = b_forms[c_i]
                                    if form is not None and not formula_data:
                                        raise AuditError("formula_export_permission", 2)
                                    rv = b_rvals[c_i]
                                    rt = b_rtypes[c_i]
                                    sid = b_styles[c_i]
                                    fcode = b_fcodes[c_i]
                                    if need_accs:
                                        accs[col - r_left].observe(k, rv, fid, fcode, form is not None)
                                    cflag = b_cflags[c_i]
                                    fopt = b_fopts[c_i]
                                    if (
                                        form is None
                                        and not cflag
                                        and not fopt
                                        and k in ("number", "percent", "currency", "date")
                                        and rv is not None
                                        and '"' not in rv
                                        and "\\" not in rv
                                    ):
                                        p1, p2, p3 = _get_style_parts(k, rt, sid, fid, fcode)
                                        append_part(f"[{col - r_left + 1}{p1}{rv}{p2}{rv}{p3}")
                                    else:
                                        cv = None if k == "blank" else (b_vals[c_i] if k == "text" else rv)
                                        append_part(dumps(
                                            [col - r_left + 1, k, cv, rt, rv, sid, fid, fcode, form, cflag, fopt],
                                            ensure_ascii=False, separators=(",", ":"), allow_nan=False,
                                        ))
                            emit_row(region.alias, expected, 1, "[" + ",".join(parts) + "]")
                            expected += 1
                        positions[region.alias] = expected

            def check_stream_clear_unrestricted(part_name: str) -> bool:
                """Fast zero-copy byte precheck: only stream-before-SST when UTF-8/ASCII sheet has no protection/hidden hints."""
                if restricted_pool:
                    return False
                with package.open(part_name) as raw_s:
                    first_chunk = raw_s.read(65536)
                    if not first_chunk:
                        return False
                    if first_chunk.startswith((b"\xff\xfe", b"\xfe\xff", b"\x00\x00")):
                        return False
                    overlap = b""
                    chunk = first_chunk
                    while chunk:
                        buf = overlap + chunk
                        if _CLEAR_CHECK_RE.search(buf):
                            return False
                        overlap = buf[-32:]
                        chunk = raw_s.read(1048576)
                return True

            cached_sheets = (
                getattr(staging_session, "canonical_ipc_paths", None)
                if staging_session is not None and getattr(staging_session, "source_sha256", "") == source_hash
                else None
            )
            all_sheets_cached = bool(
                cached_sheets
                and not restricted_pool
                and all(
                    s.alias in cached_sheets or s.alias in getattr(staging_session, "canonical_present_rows", ())
                    for s in reader.sheets
                    if any(r.sheet == s.alias for r in selected)
                )
            )

            stream_inline = all_sheets_cached or (
                not restricted_pool
                and (
                    not has_sst
                    or all(
                        check_stream_clear_unrestricted(s.part)
                        for s in reader.sheets
                        if any(r.sheet == s.alias for r in selected)
                    )
                )
            )

            with database:
                if stream_inline and has_sst and not all_sheets_cached:
                    reader.load_strings()

                for sheet in reader.sheets:
                    sheet_regions = [r for r in selected if r.sheet == sheet.alias]
                    if not sheet_regions:
                        continue
                    if sheet.visibility != "visible" or sheet.kind != "worksheet" or reader.workbook_protected:
                        raise AuditError("incomplete_export", details=(f"{sheet.alias}:sheet_inaccessible",))

                    if all_sheets_cached:
                        for batch in staging_session.iter_canonical_batches(sheet.alias, source_hash, reader.date1904):
                            if cancellation is not None:
                                cancellation.check()
                            stream_batch_to_sqlite(batch, sheet_regions)
                        for region in sheet_regions:
                            for expected in range(positions[region.alias], region.last + 1):
                                emit_row(region.alias, expected, 0, "[]")
                            flush_region_sql(region.alias)
                    elif stream_inline:
                        def _on_b(batch: CanonicalBatch, regs=sheet_regions) -> None:
                            stream_batch_to_sqlite(batch, regs)

                        out = scan_worksheet_single_pass(
                            package, sheet, policy, local_result, counters,
                            reader.styles, reader.formats, reader.date1904,
                            source_sha256=source_hash, chunk_rows=8192,
                            cancellation=cancellation, collect_batches=False,
                            on_batch=_on_b, strings=reader.strings if has_sst else None,
                            skip_numeric_decimal=True,
                            skip_date_decode=True,
                        )
                        if out.protected_aborted or out.restricted_rows or sheet.hidden_rows or sheet.hidden_columns:
                            raise AuditError("incomplete_export", details=(f"{sheet.alias}:sheet_inaccessible",))
                        if local_result.partial & {"cell_budget"}:
                            raise AuditError("incomplete_export", details=("cell_budget",))
                        for region in sheet_regions:
                            for expected in range(positions[region.alias], region.last + 1):
                                emit_row(region.alias, expected, 0, "[]")
                            flush_region_sql(region.alias)
                    else:
                        # Deferred single-pass scan (for workbooks with hidden/protected hints)
                        out = scan_worksheet_single_pass(
                            package, sheet, policy, local_result, counters,
                            reader.styles, reader.formats, reader.date1904,
                            source_sha256=source_hash, chunk_rows=8192,
                            cancellation=cancellation, collect_batches=True,
                        )
                        if out.protected_aborted:
                            raise AuditError("incomplete_export", details=(f"{sheet.alias}:sheet_inaccessible",))
                        if local_result.partial & {"cell_budget"}:
                            raise AuditError("incomplete_export", details=("cell_budget",))
                        if sheet.hidden_rows or sheet.hidden_columns:
                            restricted_pool = True
                        scanned_outputs[sheet.alias] = (sheet, sheet_regions, out)

                # Deferred sharedStrings & flush (only when not streamed inline)
                if scanned_outputs:
                    if has_sst:
                        if restricted_pool and not policy.allow_visible_shared_strings:
                            raise AuditError("incomplete_export", details=("shared_strings_restricted",))
                        if restricted_pool:
                            needed = set()
                            for _, _, out in scanned_outputs.values():
                                needed.update(out.sst_indices_needed)
                            from src.extractor import Strings, rich_text
                            reader.strings = Strings(package.limits, policy.scratch, stack, local_result, scoped=True)
                            sst_part = reader.linked("sharedStrings", "shared_strings")[0]
                            si_counter = -1
                            accepted = []

                            def allow_si(_attrs):
                                nonlocal si_counter
                                si_counter += 1
                                if si_counter in needed:
                                    accepted.append(si_counter)
                                    return True
                                return False

                            pos = 0
                            for path, e in reader.spreadsheet(sst_part, "sst", retain=("si",), conditional={"si": allow_si}):
                                idx = accepted[pos]
                                pos += 1
                                reader.strings.add_at(idx, rich_text(e, path[-1][1:].split("}", 1)[0]))
                                if not reader.strings.available:
                                    break
                            reader.strings.finish()
                        else:
                            reader.load_strings()

                    for sheet_alias, (sheet, sheet_regions, out) in scanned_outputs.items():
                        if has_sst:
                            for b in out.batches:
                                resolve_batch_shared_strings([b], reader.strings)
                        for b in out.batches:
                            stream_batch_to_sqlite(b, sheet_regions)
                        for region in sheet_regions:
                            for hr in out.restricted_rows:
                                if region.header <= hr <= region.last:
                                    raise AuditError("incomplete_export", details=(f"{region.alias}:hidden_row_in_region",))
                            for expected in range(positions[region.alias], region.last + 1):
                                emit_row(region.alias, expected, 0, "[]")
                            flush_region_sql(region.alias)

            expected_hex = {alias: h.hexdigest() for alias, h in digests.items()}
            validation = _verify_canonical_sqlite(database, expected_hex, row_counts, selected)

            model_checks = []
            model_v2_report = None
            target = None
            sheets_map = {sheet.alias: sheet.name for sheet in reader.sheets if sheet.visibility == "visible" and not sheet.protected}
            if validated_plan_v2 is not None:
                from src.v2.model_builder import execute_plan_v2
                auth_scope_rec = {
                    "allow_data_export": True,
                    "allow_formula_data": bool(formula_data),
                    "allow_visible_shared_strings": bool(policy.allow_visible_shared_strings),
                    "report_policy": policy.report_policy,
                    "selected_regions": [r.alias for r in selected],
                    "export_duckdb": bool(export_duckdb),
                    "model_sqlite": bool(model_sqlite),
                }
                model_v2_report = execute_plan_v2(
                    stage, database, result, selected, sheets_map, validated_plan_v2, limits,
                    model_sqlite=model_sqlite, threads=threads, memory_limit_mb=memory_limit_mb,
                    cancellation=cancellation, authorization_scope=auth_scope_rec,
                    run_id=stage.name,
                )
                model_checks = model_v2_report.get("checks", [])
            elif operations:
                physical = stage / "model"
                physical.mkdir()
                target = stack.enter_context(closing(connect_output(physical / "data_model.sqlite", limits)))
                ddl, model_checks = create_model(database, target, operations, by_alias)
                (physical / "schema.sql").write_text(";\n".join(ddl) + ";\n", encoding="utf-8")

            analytical_info = None
            if analytical_sql:
                analytical_info = _build_analytical_sqlite_from_canonical(
                    stage, database, selected, sheets_map, reader.date1904, operations,
                    by_alias, target, limits, result.joins, col_accumulators,
                )

            duckdb_info = None
            if export_duckdb or export_parquet:
                duckdb_info = _build_duckdb_and_parquet_export(
                    stage, database, selected, sheets_map, reader.date1904,
                    limits, col_accumulators, validation,
                    export_duckdb=export_duckdb, export_parquet=export_parquet,
                    threads=threads, memory_limit_mb=memory_limit_mb, cancellation=cancellation,
                )

            exported_body_cells = sum(outcome["explicit_cells"] for outcome in validation.values())
            cov = dict(result.coverage) if result.coverage else {}
            total_resolved_body = cov.get("resolved_region_body_cells", exported_body_cells)
            cov["exported_region_body_cells"] = exported_body_cells
            cov["unselected_region_body_cells"] = max(0, total_resolved_body - exported_body_cells)
            cov["absent_exported_positions"] = sum(
                outcome["rows"] * outcome["columns"] - outcome["explicit_cells"]
                for outcome in validation.values()
            )
            all_resolved = [r for r in result.regions if r.resolved and r.rows]
            cov["selected_region_extraction_coverage"] = (
                "all_resolved_regions" if len(selected) == len(all_resolved) else "selected_regions_subset"
            )
            cov["extraction_fidelity"] = "exact_canonical_roundtrip"
            json_file(docs / "source_mapping.json", {
                "schema": SCHEMA,
                "date_system": 1904 if reader.date1904 else 1900,
                "regions": [
                    dict(
                        r.geometry(),
                        sheet_name=sheets_map[r.sheet],
                        observed_headers=list(r.labels),
                        heading_parts=r.heading_parts,
                        source_table_name=r.name or None,
                        physical_table=table_name(r.alias),
                    )
                    for r in selected
                ],
                "model": model_checks,
                "cell_payload": [
                    "relative_column", "kind", "value", "xml_type", "xml_v",
                    "style_id", "format_id", "format_code", "formula", "cached", "formula_attributes",
                ],
                "row_present": "0 marks absence of the physical worksheet row; omitted payload cells were absent",
            })
            json_file(docs / "validation.json", {
                "schema": SCHEMA,
                "source_sha256": source_hash,
                "scope": "selected_regions_only",
                "status": "verified",
                "engine": "v2",
                "regions": validation,
                "models": model_checks,
                "analytical_sql": analytical_info,
                "duckdb_export": duckdb_info,
                "model_v2": model_v2_report,
                "coverage": cov,
                "selected_region_pass_is_not_full_workbook_reconstruction": True,
                "numeric_context_digits": 800,
                "cache_freshness": "not_evaluated",
                "workbook_objects": "outside_canonical_scope",
            })
    except ValueError:
        raise AuditError("export_row_mismatch") from None
    except sqlite3.Error:
        raise AuditError("export_storage", 5) from None

    for alias, outcome in validation.items():
        result.add("Validation", alias, "canonical_roundtrip", outcome["rows"], "exact", outcome["rows"],
                   "typed_cells_row_presence_and_duplicate_multiplicity")
        if analytical_info and alias in analytical_info["tables"]:
            result.add("Validation", alias, "analytical_roundtrip", analytical_info["tables"][alias]["rows"],
                       "exact", analytical_info["tables"][alias]["rows"], "analytical_sql_projection_verified")
        if duckdb_info and alias in duckdb_info["tables"]:
            result.add("Validation", alias, "duckdb_roundtrip", duckdb_info["tables"][alias]["rows"],
                       "exact", duckdb_info["tables"][alias]["rows"], "duckdb_export_verified")
    for check in model_checks:
        label_m = check.get("model") or check.get("step_id", "step")
        rows_m = check.get("rows") if check.get("rows") is not None else check.get("total", 0)
        op_m = check.get("operation") or check.get("op", "step")
        result.add("Validation", label_m, "model_reconciliation", rows_m, "exact", rows_m, op_m)
    if analytical_info:
        for m_info in analytical_info["models"]:
            result.add("Validation", m_info["name"], "analytical_model_roundtrip", m_info["rows"], "exact",
                       m_info["rows"], m_info["operation"])
