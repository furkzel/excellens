"""Versioned Transformation Plan (schema=2) DAG validator and DuckDB/SQLite physical builder."""
from collections import deque
from contextlib import ExitStack, closing
from decimal import Decimal, InvalidOperation, localcontext
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from typing import Any
import uuid

from src.capabilities import CapabilityState
from src.exporter import connect_output, json_file, quote_ident, safe_sql_name, source_rows, strict_json
from src.security import AuditError
from src.v2.duckdb_engine import DuckDBEngine
from src.v2.partner_contracts import canonical_json_sha256, file_sha256
from src.v2.relational import ExactRelationalVerifier
from src.v2.schema_advisor import (
    PLAN_SCHEMA_V2,
    render_as_is_mermaid,
    render_as_is_svg,
    render_mermaid_erd,
    render_to_be_mermaid,
    render_to_be_svg,
)
from src.version import version_info

ALLOWED_OPS_V2 = frozenset({
    "rename",
    "reorder",
    "safe_cast",
    "split",
    "append",
    "validate_key",
    "validate_fk",
    "decompose",
    "unpivot",
})
ALLOWED_CAST_TYPES = frozenset({"BIGINT", "INTEGER", "TINYINT", "VARCHAR", "DATE", "DECIMAL(38,10)"})


def _resolve_col_ref(col_ref: str, src_cols: list[str], region: Any = None) -> str | None:
    """Resolve exact column name, C001 positional token, or region label to actual staged SQL column."""
    if col_ref in src_cols:
        return col_ref
    if len(col_ref) == 4 and col_ref[0] == "C" and col_ref[1:].isdigit():
        idx = int(col_ref[1:]) - 1
        if 0 <= idx < len(src_cols):
            return src_cols[idx]
    lower_map = {c.casefold(): c for c in src_cols}
    if col_ref.casefold() in lower_map:
        return lower_map[col_ref.casefold()]
    if region is not None:
        labels = getattr(region, "labels", ()) or ()
        for idx, lbl in enumerate(labels):
            if idx < len(src_cols) and lbl and str(lbl).casefold() == col_ref.casefold():
                return src_cols[idx]
    return None


def _topo_sort_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    for st in steps:
        sid = st.get("step_id")
        if not isinstance(sid, str) or not sid or sid in by_id:
            raise AuditError("invalid_plan_operation", 4)
        by_id[sid] = st

    indeg: dict[str, int] = {sid: 0 for sid in by_id}
    children: dict[str, list[str]] = {sid: [] for sid in by_id}
    for sid, st in by_id.items():
        deps = st.get("depends_on", ())
        if not isinstance(deps, list):
            raise AuditError("invalid_plan", 2)
        for dep in deps:
            if dep not in by_id or dep == sid:
                raise AuditError("invalid_plan_operation", 4)
            children[dep].append(sid)
            indeg[sid] += 1

    queue = deque(sorted(sid for sid, deg in indeg.items() if deg == 0))
    ordered: list[dict[str, Any]] = []
    while queue:
        cur = queue.popleft()
        ordered.append(by_id[cur])
        for nxt in sorted(children[cur]):
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                queue.append(nxt)
    if len(ordered) != len(by_id):
        raise AuditError("invalid_plan_operation", 4)
    return ordered


def validate_plan_v2(
    path: Path,
    result: Any,
    source_hash: str,
    selected: list,
    formula_data: bool = False,
) -> dict[str, Any]:
    """Strictly validate a schema=2 transformation DAG plan against source SHA-256 and permissions."""
    incoming = strict_json(path, "invalid_plan")
    if (
        not isinstance(incoming, dict)
        or type(incoming.get("schema")) is not int
        or incoming["schema"] != PLAN_SCHEMA_V2
        or type(incoming.get("approved")) is not bool
        or not isinstance(incoming.get("steps"), list)
        or len(incoming["steps"]) > 180
    ):
        raise AuditError("invalid_plan", 2)
    if incoming.get("source_sha256") != source_hash:
        raise AuditError("stale_plan", 4)
    if incoming.get("report_policy") != getattr(result, "report_policy", "redacted"):
        raise AuditError("invalid_plan", 2)

    expected_regions = [r.geometry() for r in result.regions if r.resolved and r.rows]
    if json.dumps(incoming.get("regions"), sort_keys=True) != json.dumps(expected_regions, sort_keys=True):
        raise AuditError("invalid_plan_mapping", 4)
    expected_names = result.aliases if result.report_policy == "internal" else {}
    if json.dumps(incoming.get("internal_names", {}), sort_keys=True) != json.dumps(expected_names, sort_keys=True):
        raise AuditError("invalid_plan_mapping", 4)

    selected_map = {r.alias: r for r in selected}
    approved_steps: list[dict[str, Any]] = []
    seen_outputs: set[str] = set()
    touched_mutative_by_root: dict[str, set[str]] = {}
    seen_fd_groups: dict[str, str] = {}
    seen_decompose_cols: dict[str, list[tuple[set[str], set[str]]]] = {}

    for step in incoming["steps"]:
        if not isinstance(step, dict) or type(step.get("approved")) is not bool:
            raise AuditError("invalid_plan", 2)
        op = step.get("op")
        if op not in ALLOWED_OPS_V2:
            raise AuditError("invalid_plan_operation", 4)
        # Disallow embedded SQL or code payloads
        if any(k in step for k in ("sql", "command", "query", "code", "eval")):
            raise AuditError("invalid_plan_operation", 4)
        regs = step.get("regions")
        if not isinstance(regs, list) or not regs or any(not isinstance(r, str) for r in regs):
            raise AuditError("invalid_plan_mapping", 4)
        if any(r not in selected_map for r in regs):
            raise AuditError("invalid_plan_mapping", 4)
        if any(selected_map[r].formula_count for r in regs) and not formula_data:
            raise AuditError("formula_export_permission", 2)
        if not step["approved"]:
            continue
        if step.get("lossy") and step.get("lossy_approved") is not True:
            raise AuditError("plan_approval", 2)

        out_name = step.get("output_name")
        if not isinstance(out_name, str) or not out_name.strip():
            raise AuditError("invalid_plan", 2)
        if out_name in seen_outputs:
            raise AuditError("conflicting_operations", 4)
        seen_outputs.add(out_name)

        deps = set(step.get("depends_on", ()))
        if op in ("rename", "reorder"):
            for r in regs:
                prev_writers = touched_mutative_by_root.get(r, set())
                if prev_writers and not (prev_writers & deps):
                    raise AuditError("conflicting_operations", 4)
                touched_mutative_by_root.setdefault(r, set()).add(step["step_id"])
        if op == "decompose":
            grp_id = step.get("conflict_group_id")
            if isinstance(grp_id, str) and grp_id:
                if grp_id in seen_fd_groups:
                    raise AuditError("conflicting_operations", 4, (f"overlapping_fd_group:{grp_id}",))
                seen_fd_groups[grp_id] = step["step_id"]
            dec_cols = {str(c).casefold() for c in step.get("columns", ())}
            root_r = regs[0]
            for prev_cols, prev_sids in seen_decompose_cols.get(root_r, ()):
                if (dec_cols & prev_cols) and not (prev_sids & deps):
                    raise AuditError("conflicting_operations", 4, (f"overlapping_decompose:{root_r}",))
            seen_decompose_cols.setdefault(root_r, []).append((dec_cols, {step["step_id"]}))

        approved_steps.append(step)

    if not incoming["approved"] or not approved_steps:
        raise AuditError("plan_approval", 2)

    raw_bytes = path.read_bytes()
    plan_file_sha = hashlib.sha256(raw_bytes).hexdigest()
    plan_canon_sha = canonical_json_sha256(incoming)
    ordered = _topo_sort_steps(approved_steps)
    return {
        "schema": PLAN_SCHEMA_V2,
        "source_sha256": source_hash,
        "approved_plan_sha256": plan_file_sha,
        "approved_plan_file_sha256": plan_file_sha,
        "approved_plan_canonical_sha256": plan_canon_sha,
        "approved_plan_snapshot": incoming,
        "report_policy": incoming["report_policy"],
        "model_style": incoming.get("model_style", "conservative_relational"),
        "steps": ordered,
    }


_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?$")


def _infer_safe_analytical_column(
    raw_vals: list[str | None],
    kinds_seen: set[str],
    *,
    recommended_type: str = "VARCHAR",
    semantic_role: str = "unknown",
) -> dict[str, Any]:
    """Select an exact lossless DuckDB physical type (BIGINT, DECIMAL(p,s), DATE, TIMESTAMP, BOOLEAN, or VARCHAR fallback)."""
    non_null = [v for v in raw_vals if v is not None and v != ""]
    if not non_null:
        return {
            "recommended_type": recommended_type,
            "actual_physical_type": "VARCHAR",
            "precision": None,
            "scale": None,
            "conversion_outcome": "empty_column_varchar",
            "fallback_reason": "no_non_null_values",
        }
    if semantic_role == "identifier" or ("text" in kinds_seen and not kinds_seen <= {"date", "date_serial", "boolean"}):
        return {
            "recommended_type": recommended_type,
            "actual_physical_type": "VARCHAR",
            "precision": None,
            "scale": None,
            "conversion_outcome": "preserved_text_or_identifier",
            "fallback_reason": "identifier_or_text_canonical_fidelity",
        }
    # Preserve leading zeros or mixed formats even if raw numeric-looking strings appear
    if any(len(v) >= 2 and v[0] == "0" and v[1].isdigit() for v in non_null):
        return {
            "recommended_type": recommended_type,
            "actual_physical_type": "VARCHAR",
            "precision": None,
            "scale": None,
            "conversion_outcome": "preserved_text_or_identifier",
            "fallback_reason": "leading_zero_preservation",
        }

    if kinds_seen <= {"boolean"} and all(v.lower() in ("true", "false", "0", "1") for v in non_null):
        return {
            "recommended_type": "BOOLEAN",
            "actual_physical_type": "BOOLEAN",
            "precision": None,
            "scale": None,
            "conversion_outcome": "typed_exact_boolean",
            "fallback_reason": None,
        }

    if kinds_seen <= {"date", "date_serial"}:
        if all(_ISO_DATE_RE.match(v) or _ISO_DATE_RE.match(v[:10]) and v.endswith("T00:00:00") or v.endswith(" 00:00:00") for v in non_null):
            return {
                "recommended_type": "DATE",
                "actual_physical_type": "DATE",
                "precision": None,
                "scale": None,
                "conversion_outcome": "typed_exact_date",
                "fallback_reason": None,
            }
        if all(_ISO_DATE_RE.match(v) or _ISO_TS_RE.match(v) for v in non_null):
            return {
                "recommended_type": "TIMESTAMP",
                "actual_physical_type": "TIMESTAMP",
                "precision": None,
                "scale": None,
                "conversion_outcome": "typed_exact_timestamp",
                "fallback_reason": None,
            }
        return {
            "recommended_type": recommended_type,
            "actual_physical_type": "VARCHAR",
            "precision": None,
            "scale": None,
            "conversion_outcome": "exact_text_fallback",
            "fallback_reason": "non_iso_or_fictitious_date_value",
        }

    if kinds_seen <= {"number", "currency", "percent"}:
        max_int_digits = 1
        max_scale = 0
        all_integral = True
        min_i: int | None = None
        max_i: int | None = None
        with localcontext() as ctx:
            ctx.prec = 80
            for v in non_null:
                try:
                    d = Decimal(v)
                except (InvalidOperation, ValueError):
                    return {
                        "recommended_type": recommended_type,
                        "actual_physical_type": "VARCHAR",
                        "precision": None,
                        "scale": None,
                        "conversion_outcome": "exact_text_fallback",
                        "fallback_reason": "non_decimal_token_present",
                    }
                if not d.is_finite():
                    return {
                        "recommended_type": recommended_type,
                        "actual_physical_type": "VARCHAR",
                        "precision": None,
                        "scale": None,
                        "conversion_outcome": "exact_text_fallback",
                        "fallback_reason": "non_finite_numeric",
                    }
                tup = d.as_tuple()
                exp = int(tup.exponent)
                scale = max(0, -exp)
                int_digs = max(1, len(tup.digits) - scale) if exp < 0 else len(tup.digits) + exp
                max_int_digits = max(max_int_digits, int_digs)
                max_scale = max(max_scale, scale)
                if "." in v or exp < 0:
                    all_integral = False
                if all_integral:
                    iv = int(d)
                    min_i = iv if min_i is None else min(min_i, iv)
                    max_i = iv if max_i is None else max(max_i, iv)

        if all_integral and min_i is not None and max_i is not None and -(2**63) <= min_i and max_i <= (2**63 - 1):
            return {
                "recommended_type": "BIGINT",
                "actual_physical_type": "BIGINT",
                "precision": 19,
                "scale": 0,
                "conversion_outcome": "typed_exact_bigint",
                "fallback_reason": None,
            }
        req_prec = max(1, max_int_digits + max_scale)
        if req_prec <= 38 and max_scale <= 18:
            sql_t = f"DECIMAL({req_prec},{max_scale})"
            return {
                "recommended_type": recommended_type if recommended_type != "VARCHAR" else sql_t,
                "actual_physical_type": sql_t,
                "precision": req_prec,
                "scale": max_scale,
                "conversion_outcome": "typed_exact_decimal",
                "fallback_reason": None,
            }
        return {
            "recommended_type": recommended_type,
            "actual_physical_type": "VARCHAR",
            "precision": req_prec,
            "scale": max_scale,
            "conversion_outcome": "exact_text_fallback",
            "fallback_reason": f"exceeds_duckdb_decimal_38_precision(p={req_prec},s={max_scale})",
        }

    return {
        "recommended_type": recommended_type,
        "actual_physical_type": "VARCHAR",
        "precision": None,
        "scale": None,
        "conversion_outcome": "exact_text_fallback",
        "fallback_reason": f"mixed_or_unsupported_kinds:{','.join(sorted(kinds_seen))}",
    }


def _load_canonical_into_duckdb(
    duck: DuckDBEngine,
    canon_db: sqlite3.Connection,
    region: Any,
    table_name_out: str,
    col_names: dict[str, str] | None = None,
    *,
    advice_table: dict[str, Any] | None = None,
    type_reports_out: list[dict[str, Any]] | None = None,
) -> tuple[list[str], dict[str, Decimal]]:
    """Load canonical cells into DuckDB with exact verified analytical types (BIGINT/DECIMAL/DATE/TIMESTAMP/BOOLEAN/VARCHAR)."""
    import polars as pl

    width = region.width
    src_col_ids = [f"C{i:03}" for i in range(1, width + 1)]
    used_cols = {"_source_region", "_source_row", "_row_present"}
    out_cols: list[str] = []
    for cid in src_col_ids:
        raw_nm = (col_names or {}).get(cid) or cid.lower()
        out_cols.append(safe_sql_name(raw_nm, used_cols, cid.lower()))

    adv_cols = {
        c.get("source_col_id"): c for c in (advice_table or {}).get("columns", ())
    }

    rows_cached: list[tuple[int, int, list[str | None]]] = []
    kinds_by_col: list[set[str]] = [set() for _ in out_cols]
    vals_by_col: list[list[str | None]] = [[] for _ in out_cols]
    dec_sums: dict[str, Decimal] = {cn: Decimal(0) for cn in out_cols}

    with closing(source_rows(canon_db, region.alias)) as cur:
        for row_num, present, payload in cur:
            by_c = {cell[0]: cell for cell in json.loads(payload)}
            row_strs: list[str | None] = []
            for idx, cn in enumerate(out_cols, 1):
                cell = by_c.get(idx)
                if cell is None or cell[1] == "blank":
                    row_strs.append(None)
                else:
                    kind = cell[1]
                    kinds_by_col[idx - 1].add(kind)
                    val = cell[2] if kind == "text" else (cell[4] if cell[4] is not None else cell[2])
                    if kind == "date" and cell[2] is not None:
                        val = cell[2]
                    if val is not None and kind in ("number", "currency", "percent"):
                        with localcontext() as ctx:
                            ctx.prec = 80
                            try:
                                dec_sums[cn] += Decimal(str(val))
                            except Exception:
                                pass
                    s_val = None if val is None else str(val)
                    row_strs.append(s_val)
                    vals_by_col[idx - 1].append(s_val)
            rows_cached.append((row_num, present, row_strs))

    col_specs: list[dict[str, Any]] = []
    col_defs: list[tuple[str, str]] = [
        ("_source_region", "VARCHAR NOT NULL"),
        ("_source_row", "BIGINT PRIMARY KEY"),
        ("_row_present", "TINYINT NOT NULL"),
    ]
    raw_stage_defs: list[tuple[str, str]] = [
        ("_source_region", "VARCHAR NOT NULL"),
        ("_source_row", "BIGINT PRIMARY KEY"),
        ("_row_present", "TINYINT NOT NULL"),
    ]
    for idx, (cid, cn) in enumerate(zip(src_col_ids, out_cols, strict=True)):
        adv_c = adv_cols.get(cid) or {}
        rec_t = adv_c.get("sql_type", "VARCHAR")
        s_role = adv_c.get("semantic_role") or (region.columns[idx].role if idx < len(region.columns) else "unknown")
        info = _infer_safe_analytical_column(
            vals_by_col[idx],
            kinds_by_col[idx],
            recommended_type=rec_t,
            semantic_role=s_role,
        )
        info["table_name"] = table_name_out
        info["column_name"] = cn
        info["source_col_id"] = cid
        col_specs.append(info)
        if type_reports_out is not None:
            type_reports_out.append(info)
        col_defs.append((cn, info["actual_physical_type"]))
        raw_stage_defs.append((cn, "VARCHAR"))

    raw_stage_name = f"__raw_stage_{table_name_out}"
    duck.create_typed_table(raw_stage_name, raw_stage_defs)
    duck.create_typed_table(table_name_out, col_defs)

    polars_cols = ["_source_region", "_source_row", "_row_present", *out_cols]
    polars_schema = {"_source_region": pl.String, "_source_row": pl.Int64, "_row_present": pl.Int8, **{cn: pl.String for cn in out_cols}}
    buf: dict[str, list[Any]] = {c: [] for c in polars_cols}
    for row_num, present, row_strs in rows_cached:
        buf["_source_region"].append(region.alias)
        buf["_source_row"].append(row_num)
        buf["_row_present"].append(present)
        for idx, cn in enumerate(out_cols):
            buf[cn].append(row_strs[idx])
        if len(buf["_source_row"]) >= 8192:
            duck.insert_polars(raw_stage_name, pl.DataFrame(buf, schema=polars_schema))
            for lst in buf.values():
                lst.clear()
    if buf["_source_row"]:
        duck.insert_polars(raw_stage_name, pl.DataFrame(buf, schema=polars_schema))

    cast_exprs = ['"_source_region"', '"_source_row"', '"_row_present"']
    for info in col_specs:
        cn = info["column_name"]
        qc = quote_ident(cn)
        pt = info["actual_physical_type"]
        if pt == "VARCHAR":
            cast_exprs.append(qc)
        elif pt == "DATE":
            cast_exprs.append(f"CAST(SUBSTR({qc}, 1, 10) AS DATE) AS {qc}")
        else:
            cast_exprs.append(f"CAST({qc} AS {pt}) AS {qc}")

    duck.conn.execute(
        f"INSERT INTO {quote_ident(table_name_out)} SELECT {', '.join(cast_exprs)} FROM {quote_ident(raw_stage_name)}"
    )
    duck.conn.execute(f"DROP TABLE {quote_ident(raw_stage_name)}")
    return out_cols, dec_sums


def verify_unpivot_equivalence(
    duck: DuckDBEngine,
    src_tbl: str,
    unpivoted_tbl: str,
    id_cols: list[str],
    val_cols: list[str],
    p_labels: list[str],
    key_col_name: str,
    val_col_name: str,
    expected_dec: Decimal,
) -> dict[str, Any]:
    """Strong coordinate-to-value, null/blank, multiplicity, and Decimal validation for unpivoted tables."""
    in_rows = duck.exact_row_count(src_tbl)
    out_rows = duck.exact_row_count(unpivoted_tbl)
    if out_rows != in_rows * len(val_cols):
        raise AuditError("export_row_mismatch", 4, ("unpivot_row_count_mismatch",))

    id_sel = ", ".join(quote_ident(c) for c in ["_source_region", "_source_row", "_row_present", *id_cols])
    q_k = quote_ident(key_col_name)
    q_v = quote_ident(val_col_name)
    q_unp = quote_ident(unpivoted_tbl)

    expected_union = " UNION ALL ".join(
        f"SELECT {id_sel}, '{str(plbl).replace(chr(39), chr(39) * 2)}' AS {q_k}, "
        f"CAST({quote_ident(vc)} AS VARCHAR) AS {q_v} FROM {quote_ident(src_tbl)}"
        for vc, plbl in zip(val_cols, p_labels, strict=True)
    )
    actual_proj = f"SELECT {id_sel}, CAST({q_k} AS VARCHAR) AS {q_k}, CAST({q_v} AS VARCHAR) AS {q_v} FROM {q_unp}"

    diff_missing = int(duck.conn.execute(f"SELECT COUNT(*) FROM (({expected_union}) EXCEPT ALL ({actual_proj}))").fetchone()[0])
    diff_extra = int(duck.conn.execute(f"SELECT COUNT(*) FROM (({actual_proj}) EXCEPT ALL ({expected_union}))").fetchone()[0])
    if diff_missing != 0 or diff_extra != 0:
        raise AuditError("export_row_mismatch", 4, ("unpivot_coordinate_mismatch",))

    period_stats: list[dict[str, Any]] = []
    for vc, plbl in zip(val_cols, p_labels, strict=True):
        esc_lbl = str(plbl).replace("'", "''")
        s_nonnull, s_null, s_empty = duck.conn.execute(
            f"SELECT COUNT({quote_ident(vc)}), COUNT(*) - COUNT({quote_ident(vc)}), "
            f"SUM(CASE WHEN CAST({quote_ident(vc)} AS VARCHAR) = '' THEN 1 ELSE 0 END) "
            f"FROM {quote_ident(src_tbl)}"
        ).fetchone()
        u_cnt, u_nonnull, u_null, u_empty = duck.conn.execute(
            f"SELECT COUNT(*), COUNT({q_v}), COUNT(*) - COUNT({q_v}), "
            f"SUM(CASE WHEN CAST({q_v} AS VARCHAR) = '' THEN 1 ELSE 0 END) "
            f"FROM {q_unp} WHERE {q_k} = '{esc_lbl}'"
        ).fetchone()
        if int(u_cnt) != in_rows or int(u_nonnull) != int(s_nonnull) or int(u_null) != int(s_null) or int(u_empty or 0) != int(s_empty or 0):
            raise AuditError("export_row_mismatch", 4, (f"unpivot_period_mismatch:{plbl}",))
        period_stats.append({
            "period_label": str(plbl),
            "source_col": vc,
            "rows": int(u_cnt),
            "nonnull": int(u_nonnull),
            "nulls": int(u_null),
            "empty_strings": int(u_empty or 0),
        })

    grp_cols = ", ".join(quote_ident(c) for c in [*id_cols, key_col_name, val_col_name])
    dup_diff = int(duck.conn.execute(
        f"SELECT COUNT(*) FROM ("
        f"(SELECT {grp_cols}, COUNT(*) AS _m FROM ({expected_union}) GROUP BY ALL) "
        f"EXCEPT ALL "
        f"(SELECT {grp_cols}, COUNT(*) AS _m FROM ({actual_proj}) GROUP BY ALL)"
        f")"
    ).fetchone()[0])
    if dup_diff != 0:
        raise AuditError("export_row_mismatch", 4, ("unpivot_multiplicity_mismatch",))

    got_vals = duck.conn.execute(f"SELECT {q_v} FROM {q_unp} WHERE {q_v} IS NOT NULL").fetchall()
    actual_dec = Decimal(0)
    for (gv,) in got_vals:
        s_v = str(gv)
        if not s_v:
            continue
        actual_dec += Decimal(s_v)
    if actual_dec != expected_dec:
        raise AuditError("export_row_mismatch", 4, ("unpivot_decimal_mismatch",))

    return {
        "coordinate_equivalence_verified": True,
        "bag_semantics_diff": {"missing": diff_missing, "extra": diff_extra},
        "multiplicity_verified": True,
        "period_checks": period_stats,
        "exact_decimal_total": str(expected_dec),
    }


def execute_plan_v2(
    stage: Path,
    canon_db: sqlite3.Connection,
    result: Any,
    selected: list,
    sheets_map: dict[str, str],
    validated_plan: dict[str, Any],
    limits: Any,
    *,
    model_sqlite: bool = False,
    threads: int = 4,
    memory_limit_mb: int = 512,
    cancellation: Any = None,
    authorization_scope: dict[str, Any] | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Execute validated schema=2 DAG steps inside hardened DuckDB and verify lossless/financial reconciliation."""
    physical = stage / "model"
    physical.mkdir(exist_ok=True)
    docs = stage / "documentation"
    docs.mkdir(exist_ok=True)
    duck_tmp = stage / ".model_ducktmp"
    duck_tmp.mkdir(exist_ok=True)
    duck_path = physical / "data_model.duckdb"
    used_tables = {"_model_metadata"}
    by_alias = {r.alias: r for r in selected}

    ddl_log: list[str] = []
    lineage_records: list[dict[str, Any]] = []
    validation_records: list[dict[str, Any]] = []
    fk_validations: list[dict[str, Any]] = []
    key_constraints_detail: list[dict[str, Any]] = []
    type_conversions: list[dict[str, Any]] = []
    effective_run_id = run_id or uuid.uuid4().hex
    auth_scope_record = dict(authorization_scope or {
        "report_policy": validated_plan.get("report_policy", "redacted"),
        "model_sqlite": bool(model_sqlite),
        "selected_regions": [r.alias for r in selected],
    })
    advice = getattr(result, "schema_advice", None)
    advice_by_region = {t["source_region"]: t for t in getattr(advice, "tables", ())} if advice else {}
    data_dictionary: dict[str, Any] = {
        "schema": PLAN_SCHEMA_V2,
        "versions": version_info(),
        "run_id": effective_run_id,
        "source_sha256": validated_plan["source_sha256"],
        "approved_plan_sha256": validated_plan.get("approved_plan_sha256", ""),
        "approved_plan_file_sha256": validated_plan.get("approved_plan_file_sha256", ""),
        "approved_plan_canonical_sha256": validated_plan.get("approved_plan_canonical_sha256", ""),
        "model_style": validated_plan["model_style"],
        "tables": {},
        "type_conversions": type_conversions,
        "views": [],
        "indexes": [],
    }

    region_tables: dict[str, tuple[str, list[str], dict[str, Decimal]]] = {}
    step_tables: dict[str, tuple[str, list[str], dict[str, Decimal]]] = {}

    with DuckDBEngine(
        duck_path,
        threads=threads,
        memory_limit_mb=memory_limit_mb,
        temp_directory=duck_tmp,
        max_temp_mb=max(256, limits.export_bytes // (1024 * 1024)),
        read_only=False,
    ) as duck:
        verifier = ExactRelationalVerifier(duck)

        def ensure_base(region_alias: str, desired_name: str | None = None, col_names: dict[str, str] | None = None):
            if region_alias in region_tables and desired_name is None:
                return region_tables[region_alias]
            reg = by_alias[region_alias]
            tname = safe_sql_name(desired_name or f"raw_{region_alias}", used_tables, f"raw_{region_alias.replace('/', '_')}")
            cols, dsums = _load_canonical_into_duckdb(
                duck,
                canon_db,
                reg,
                tname,
                col_names=col_names,
                advice_table=advice_by_region.get(region_alias),
                type_reports_out=type_conversions,
            )
            ddl = f"-- Materialized {tname} from {region_alias} ({reg.rows} rows)"
            ddl_log.append(ddl)
            if region_alias not in region_tables:
                region_tables[region_alias] = (tname, cols, dsums)
            return tname, cols, dsums

        for step in validated_plan["steps"]:
            if cancellation is not None:
                cancellation.check()
            op = step["op"]
            sid = step["step_id"]
            regs = step["regions"]
            lead = regs[0]
            out_raw = step["output_name"]
            in_tbl_hint = step.get("input_table")

            def resolve_input():
                if in_tbl_hint and in_tbl_hint in step_tables:
                    return step_tables[in_tbl_hint]
                return ensure_base(lead)

            if op == "rename":
                col_map = step.get("column_names") or step.get("renames")
                tname, cols, dsums = ensure_base(lead, desired_name=out_raw, col_names=col_map)
                # Verify exact row count
                cnt = duck.exact_row_count(tname)
                if cnt != by_alias[lead].rows:
                    raise AuditError("export_row_mismatch", 4)
                step_tables[tname] = (tname, cols, dsums)
                region_tables[lead] = (tname, cols, dsums)
                data_dictionary["tables"][tname] = {"source_region": lead, "columns": cols, "rows": cnt}
                lineage_records.append({"step_id": sid, "op": op, "sources": [lead], "output": tname, "rows": cnt, "lossy": False})
                validation_records.append({"step_id": sid, "op": op, "status": "verified", "rows": cnt})

            elif op == "reorder":
                src_tbl, src_cols, dsums = resolve_input()
                order_cols = step.get("columns", [])
                if not isinstance(order_cols, list) or len(order_cols) != len(src_cols):
                    raise AuditError("invalid_plan_operation", 4)
                # Map C001.. OR exact sql column names
                col_lookup = {f"C{i:03}": c for i, c in enumerate(src_cols, 1)}
                mapped = [col_lookup.get(c, c) for c in order_cols]
                if sorted(mapped) != sorted(src_cols):
                    raise AuditError("invalid_plan_operation", 4)
                tname = safe_sql_name(out_raw, used_tables, out_raw)
                proj = ", ".join(quote_ident(c) for c in ["_source_region", "_source_row", "_row_present", *mapped])
                ddl = f"CREATE TABLE {quote_ident(tname)} AS SELECT {proj} FROM {quote_ident(src_tbl)}"
                duck.conn.execute(ddl)
                ddl_log.append(ddl)
                cnt = duck.exact_row_count(tname)
                if cnt != duck.exact_row_count(src_tbl):
                    raise AuditError("export_row_mismatch", 4)
                step_tables[tname] = (tname, mapped, dsums)
                data_dictionary["tables"][tname] = {"source_region": lead, "columns": mapped, "rows": cnt}
                lineage_records.append({"step_id": sid, "op": op, "sources": [src_tbl], "output": tname, "rows": cnt, "lossy": False})
                validation_records.append({"step_id": sid, "op": op, "status": "verified", "rows": cnt})

            elif op == "safe_cast":
                src_tbl, src_cols, dsums = resolve_input()
                casts = step.get("casts", {})
                if not isinstance(casts, dict) or not casts:
                    raise AuditError("invalid_plan_operation", 4)
                for c_k, tgt_t in casts.items():
                    if c_k not in src_cols or tgt_t not in ALLOWED_CAST_TYPES:
                        raise AuditError("invalid_plan_operation", 4)
                # Fail-closed check for ANY lossy / non-castable non-null values unless lossy_approved
                for c_k, tgt_t in casts.items():
                    qc = quote_ident(c_k)
                    bad_cnt = int(duck.conn.execute(
                        f"SELECT COUNT(*) FROM {quote_ident(src_tbl)} WHERE {qc} IS NOT NULL AND TRY_CAST({qc} AS {tgt_t}) IS NULL"
                    ).fetchone()[0])
                    if bad_cnt > 0 and not step.get("lossy_approved"):
                        raise AuditError("export_row_mismatch", 4, (f"safe_cast_failed:{c_k}",))
                tname = safe_sql_name(out_raw, used_tables, out_raw)
                sel_parts = ['"_source_region"', '"_source_row"', '"_row_present"']
                for c_k in src_cols:
                    qc = quote_ident(c_k)
                    if c_k in casts:
                        sel_parts.append(f"TRY_CAST({qc} AS {casts[c_k]}) AS {qc}")
                    else:
                        sel_parts.append(qc)
                ddl = f"CREATE TABLE {quote_ident(tname)} AS SELECT {', '.join(sel_parts)} FROM {quote_ident(src_tbl)}"
                duck.conn.execute(ddl)
                ddl_log.append(ddl)
                cnt = duck.exact_row_count(tname)
                if cnt != duck.exact_row_count(src_tbl):
                    raise AuditError("export_row_mismatch", 4)
                step_tables[tname] = (tname, src_cols, dsums)
                data_dictionary["tables"][tname] = {"source_region": lead, "columns": src_cols, "rows": cnt, "casts": casts}
                lineage_records.append({"step_id": sid, "op": op, "sources": [src_tbl], "output": tname, "rows": cnt, "lossy": bool(step.get("lossy"))})
                validation_records.append({"step_id": sid, "op": op, "status": "verified", "rows": cnt})

            elif op == "split":
                src_tbl, src_cols, dsums = resolve_input()
                where_col = step.get("where_col")
                where_vals = step.get("where_values")
                if where_col not in src_cols or not isinstance(where_vals, list) or not where_vals:
                    raise AuditError("invalid_plan_operation", 4)
                t_match = safe_sql_name(f"{out_raw}_matched", used_tables, f"{out_raw}_m")
                t_rem = safe_sql_name(f"{out_raw}_remainder", used_tables, f"{out_raw}_r")
                qc = quote_ident(where_col)
                placeholders = ", ".join("?" for _ in where_vals)
                ddl1 = f"CREATE TABLE {quote_ident(t_match)} AS SELECT * FROM {quote_ident(src_tbl)} WHERE {qc} IN ({placeholders})"
                ddl2 = f"CREATE TABLE {quote_ident(t_rem)} AS SELECT * FROM {quote_ident(src_tbl)} WHERE {qc} IS NULL OR {qc} NOT IN ({placeholders})"
                duck.conn.execute(ddl1, list(where_vals))
                duck.conn.execute(ddl2, list(where_vals))
                ddl_log.extend([ddl1, ddl2])
                c_src = duck.exact_row_count(src_tbl)
                c_m = duck.exact_row_count(t_match)
                c_r = duck.exact_row_count(t_rem)
                if c_m + c_r != c_src:
                    raise AuditError("export_row_mismatch", 4)
                step_tables[t_match] = (t_match, src_cols, {})
                step_tables[t_rem] = (t_rem, src_cols, {})
                data_dictionary["tables"][t_match] = {"source_region": lead, "columns": src_cols, "rows": c_m}
                data_dictionary["tables"][t_rem] = {"source_region": lead, "columns": src_cols, "rows": c_r}
                lineage_records.append({"step_id": sid, "op": op, "sources": [src_tbl], "output": [t_match, t_rem], "rows": c_src, "lossy": False})
                validation_records.append({"step_id": sid, "op": op, "status": "verified", "rows_matched": c_m, "rows_remainder": c_r, "total": c_src})

            elif op == "append":
                if len(regs) < 2:
                    raise AuditError("invalid_plan_operation", 4)
                loaded = [ensure_base(r) for r in regs]
                base_cols = loaded[0][1]
                for _, cols_r, _ in loaded[1:]:
                    if len(cols_r) != len(base_cols):
                        raise AuditError("invalid_plan_operation", 4)
                tname = safe_sql_name(out_raw, used_tables, out_raw)
                unions = []
                for idx_l, (rtbl, rcols, _) in enumerate(loaded):
                    sel = ['"_source_region"', '"_source_row"', '"_row_present"'] + [
                        f"{quote_ident(rc)} AS {quote_ident(bc)}" for rc, bc in zip(rcols, base_cols, strict=True)
                    ]
                    unions.append(f"SELECT {', '.join(sel)} FROM {quote_ident(rtbl)}")
                ddl = f"CREATE TABLE {quote_ident(tname)} AS " + " UNION ALL ".join(unions)
                duck.conn.execute(ddl)
                ddl_log.append(ddl)
                expected_cnt = sum(duck.exact_row_count(rtbl) for rtbl, _, _ in loaded)
                actual_cnt = duck.exact_row_count(tname)
                if actual_cnt != expected_cnt:
                    raise AuditError("export_row_mismatch", 4)
                step_tables[tname] = (tname, base_cols, {})
                data_dictionary["tables"][tname] = {"source_regions": list(regs), "columns": base_cols, "rows": actual_cnt}
                lineage_records.append({"step_id": sid, "op": op, "sources": list(regs), "output": tname, "rows": actual_cnt, "lossy": False})
                validation_records.append({"step_id": sid, "op": op, "status": "verified", "rows": actual_cnt})

            elif op == "validate_key":
                src_tbl, src_cols, _ = resolve_input()
                raw_keys = step.get("columns", [])
                if not isinstance(raw_keys, list) or not raw_keys:
                    raise AuditError("invalid_plan_operation", 4)
                key_cols = [_resolve_col_ref(str(c), src_cols, by_alias[lead]) for c in raw_keys]
                if any(c is None for c in key_cols):
                    raise AuditError("invalid_plan_operation", 4)
                resolved_keys = [c for c in key_cols if c is not None]
                res_k = (
                    verifier.verify_single_key_detailed(src_tbl, resolved_keys[0], lead, cancellation)
                    if len(resolved_keys) == 1
                    else verifier.verify_composite_key_detailed(src_tbl, resolved_keys, lead, cancellation)
                )
                if not res_k["is_unique_key"]:
                    raise AuditError("export_row_mismatch", 4, (f"key_constraint_failed:{src_tbl}",))
                key_constraints_detail.append({
                    "table_name": src_tbl,
                    "source_region": lead,
                    "source_row_pk": "_source_row (physically enforced PRIMARY KEY on base region tables)",
                    "verified_business_keys": resolved_keys,
                    "approved_business_constraint": True,
                    "physically_enforced": False,
                    "enforcement_state": "validation_only_analytical",
                    "null_rows": res_k.get("null_rows", 0),
                })
                validation_records.append({"step_id": sid, "op": op, "status": "verified", "enforcement_state": "validation_only_analytical", "key_check": res_k})
                lineage_records.append({"step_id": sid, "op": op, "sources": [src_tbl], "output": out_raw, "rows": res_k["row_count"], "lossy": False})

            elif op == "validate_fk":
                if len(regs) != 2:
                    raise AuditError("invalid_plan_operation", 4)
                s_tbl, s_cols, _ = region_tables[regs[0]] if regs[0] in region_tables else ensure_base(regs[0])
                t_tbl, t_cols, _ = region_tables[regs[1]] if regs[1] in region_tables else ensure_base(regs[1])
                raw_s = step.get("source_columns") or ([s_cols[0]] if s_cols else [])
                raw_t = step.get("target_columns") or ([t_cols[0]] if t_cols else [])
                s_col_req = [_resolve_col_ref(str(c), s_cols, by_alias[regs[0]]) for c in raw_s]
                t_col_req = [_resolve_col_ref(str(c), t_cols, by_alias[regs[1]]) for c in raw_t]
                if any(c is None for c in s_col_req) or any(c is None for c in t_col_req) or not s_col_req:
                    raise AuditError("invalid_plan_operation", 4)
                s_resolved = [c for c in s_col_req if c is not None]
                t_resolved = [c for c in t_col_req if c is not None]
                res_fk = verifier.verify_inclusion_detailed(
                    s_tbl, s_resolved,
                    t_tbl, t_resolved,
                    src_region_alias=regs[0], tgt_region_alias=regs[1], cancellation=cancellation,
                )
                if not res_fk["valid_fk_candidate"]:
                    raise AuditError("export_row_mismatch", 4, (f"fk_constraint_failed:{regs[0]}->{regs[1]}",))
                fk_entry = {
                    "step_id": sid,
                    "source_region": regs[0],
                    "source_table": s_tbl,
                    "source_columns": s_resolved,
                    "target_region": regs[1],
                    "target_table": t_tbl,
                    "target_columns": t_resolved,
                    "observation_state": "full_population_verified",
                    "business_approval_state": "approved_in_plan",
                    "enforcement_state": "validation_only_analytical",
                    "fk_check": res_fk,
                }
                fk_validations.append(fk_entry)
                validation_records.append({
                    "step_id": sid,
                    "op": op,
                    "status": "verified",
                    "observation_state": "full_population_verified",
                    "business_approval_state": "approved_in_plan",
                    "enforcement_state": "validation_only_analytical",
                    "fk_check": res_fk,
                })
                lineage_records.append({"step_id": sid, "op": op, "sources": [s_tbl, t_tbl], "output": out_raw, "rows": res_fk["source_rows"], "lossy": False})

            elif op == "decompose":
                src_tbl, src_cols, dsums = resolve_input()
                raw_pair = step.get("columns", [])
                if len(raw_pair) != 2:
                    raise AuditError("invalid_plan_operation", 4)
                col_lookup = {f"C{i:03}": c for i, c in enumerate(src_cols, 1)}
                det_c = col_lookup.get(raw_pair[0], raw_pair[0])
                dep_c = col_lookup.get(raw_pair[1], raw_pair[1])
                if det_c not in src_cols or dep_c not in src_cols or det_c == dep_c:
                    raise AuditError("invalid_plan_operation", 4)

                # Verify exact non-null FD before decomposing
                fd_chk = verifier.verify_functional_dependency_detailed(src_tbl, [det_c], dep_c, lead, cancellation)
                if not fd_chk["holds_exact"] or fd_chk["null_determinant_rows"] > 0 or fd_chk["null_dependent_rows"] > 0:
                    raise AuditError("lossless_join", 4)

                m_base = safe_sql_name(f"{out_raw}_base", used_tables, f"{out_raw}_b")
                m_dim = safe_sql_name(f"{out_raw}_dim", used_tables, f"{out_raw}_d")
                base_cols = [c for c in src_cols if c != dep_c]
                q_all_base = ", ".join(quote_ident(c) for c in ["_source_region", "_source_row", "_row_present", *base_cols])
                qdet = quote_ident(det_c)
                qdep = quote_ident(dep_c)
                ddl_b = f"CREATE TABLE {quote_ident(m_base)} AS SELECT {q_all_base} FROM {quote_ident(src_tbl)}"
                ddl_d = f"CREATE TABLE {quote_ident(m_dim)} AS SELECT DISTINCT {qdet}, {qdep} FROM {quote_ident(src_tbl)}"
                duck.conn.execute(ddl_b)
                duck.conn.execute(ddl_d)
                ddl_log.extend([ddl_b, ddl_d])

                # Full bag-semantics lossless join verification (EXCEPT ALL in BOTH directions!)
                orig_cols_sql = ", ".join(quote_ident(c) for c in ["_source_region", "_source_row", "_row_present", *src_cols])
                rejoined_cols_sql = ", ".join(
                    f"b.{quote_ident(c)}" if c != dep_c else f"d.{qdep}"
                    for c in ["_source_region", "_source_row", "_row_present", *src_cols]
                )
                diff1 = int(duck.conn.execute(
                    f"SELECT COUNT(*) FROM ("
                    f"(SELECT {orig_cols_sql} FROM {quote_ident(src_tbl)}) "
                    f"EXCEPT ALL "
                    f"(SELECT {rejoined_cols_sql} "
                    f"FROM {quote_ident(m_base)} b JOIN {quote_ident(m_dim)} d ON b.{qdet} = d.{qdet})"
                    f")"
                ).fetchone()[0])
                diff2 = int(duck.conn.execute(
                    f"SELECT COUNT(*) FROM ("
                    f"(SELECT {rejoined_cols_sql} "
                    f"FROM {quote_ident(m_base)} b JOIN {quote_ident(m_dim)} d ON b.{qdet} = d.{qdet}) "
                    f"EXCEPT ALL "
                    f"(SELECT {orig_cols_sql} FROM {quote_ident(src_tbl)})"
                    f")"
                ).fetchone()[0])
                if diff1 != 0 or diff2 != 0:
                    raise AuditError("lossless_join", 4)

                c_b = duck.exact_row_count(m_base)
                c_d = duck.exact_row_count(m_dim)
                step_tables[m_base] = (m_base, base_cols, dsums)
                step_tables[m_dim] = (m_dim, [det_c, dep_c], {})
                data_dictionary["tables"][m_base] = {"source_region": lead, "columns": base_cols, "rows": c_b}
                data_dictionary["tables"][m_dim] = {"source_region": lead, "columns": [det_c, dep_c], "rows": c_d, "pk": [det_c]}
                lineage_records.append({"step_id": sid, "op": op, "sources": [src_tbl], "output": [m_base, m_dim], "rows": c_b, "lossy": False})
                validation_records.append({"step_id": sid, "op": op, "status": "verified", "bag_semantics_lossless": True, "rows_base": c_b, "rows_dim": c_d})

            elif op == "unpivot":
                src_tbl, src_cols, dsums = resolve_input()
                col_lookup = {f"C{i:03}": c for i, c in enumerate(src_cols, 1)}
                id_cols = [col_lookup.get(c, c) for c in step.get("id_columns", [])]
                val_cols = [col_lookup.get(c, c) for c in step.get("value_columns", [])]
                p_labels = step.get("period_labels") or val_cols
                key_col_name = safe_sql_name(step.get("key_column_name", "period_label"), set(id_cols), "period_label")
                val_col_name = safe_sql_name(step.get("value_column_name", "metric_value"), {*id_cols, key_col_name}, "metric_value")
                if not val_cols or len(p_labels) != len(val_cols) or any(c not in src_cols for c in [*id_cols, *val_cols]):
                    raise AuditError("invalid_plan_operation", 4)

                tname = safe_sql_name(out_raw, used_tables, out_raw)
                id_sel = ", ".join(quote_ident(c) for c in ["_source_region", "_source_row", "_row_present", *id_cols])
                q_k = quote_ident(key_col_name)
                q_v = quote_ident(val_col_name)
                union_branches = []
                for vc, plbl in zip(val_cols, p_labels, strict=True):
                    esc_lbl = str(plbl).replace("'", "''")
                    union_branches.append(
                        f"SELECT {id_sel}, '{esc_lbl}' AS {q_k}, {quote_ident(vc)} AS {q_v} FROM {quote_ident(src_tbl)}"
                    )
                ddl = f"CREATE TABLE {quote_ident(tname)} AS " + " UNION ALL ".join(union_branches)
                duck.conn.execute(ddl)
                ddl_log.append(ddl)

                expected_dec = sum((dsums.get(vc, Decimal(0)) for vc in val_cols), Decimal(0))
                unpivot_ev = verify_unpivot_equivalence(
                    duck,
                    src_tbl,
                    tname,
                    id_cols,
                    val_cols,
                    list(p_labels),
                    key_col_name,
                    val_col_name,
                    expected_dec,
                )
                out_rows = duck.exact_row_count(tname)

                step_tables[tname] = (tname, [*id_cols, key_col_name, val_col_name], {val_col_name: expected_dec})
                data_dictionary["tables"][tname] = {
                    "source_region": lead,
                    "columns": [*id_cols, key_col_name, val_col_name],
                    "rows": out_rows,
                    "exact_decimal_total": str(expected_dec),
                }
                lineage_records.append({"step_id": sid, "op": op, "sources": [src_tbl], "output": tname, "rows": out_rows, "lossy": False})
                validation_records.append({
                    "step_id": sid,
                    "op": op,
                    "status": "verified",
                    "rows": out_rows,
                    **unpivot_ev,
                })

        # Materialize schema advisor views & recommended indexes cleanly if base tables exist
        advice = getattr(result, "schema_advice", None)
        if advice is not None:
            for idx_item in getattr(advice, "indexes", ()):
                tbl = idx_item["table"]
                if tbl in step_tables:
                    cols_sql = ", ".join(quote_ident(c) for c in idx_item["columns"])
                    idx_ddl = f"CREATE INDEX IF NOT EXISTS {quote_ident(idx_item['index_name'])} ON {quote_ident(tbl)} ({cols_sql})"
                    try:
                        duck.conn.execute(idx_ddl)
                        ddl_log.append(idx_ddl)
                        data_dictionary["indexes"].append(idx_item)
                    except Exception:
                        pass
        duck.commit()

        # Introspect actual physical DuckDB catalog to emit standalone executable schema.sql
        cat_tables = duck.conn.execute("SELECT table_name, sql FROM duckdb_tables() WHERE internal = false ORDER BY table_name").fetchall()
        cat_views = duck.conn.execute("SELECT view_name, sql FROM duckdb_views() WHERE internal = false ORDER BY view_name").fetchall()
        cat_indexes = duck.conn.execute("SELECT index_name, sql FROM duckdb_indexes() ORDER BY index_name").fetchall()

        ddl_stmts: list[str] = []
        for _, sql_stmt in cat_tables:
            if sql_stmt:
                ddl_stmts.append(sql_stmt.rstrip(";"))
        for _, sql_stmt in cat_views:
            if sql_stmt:
                ddl_stmts.append(sql_stmt.rstrip(";"))
        for _, sql_stmt in cat_indexes:
            if sql_stmt:
                ddl_stmts.append(sql_stmt.rstrip(";"))
        executable_schema_sql = ";\n".join(ddl_stmts) + ";\n" if ddl_stmts else ""

        if ddl_stmts:
            with DuckDBEngine(":memory:", threads=1, memory_limit_mb=128) as verify_duck:
                for stmt in ddl_stmts:
                    verify_duck.conn.execute(stmt)
                recreated_tables = {r[0] for r in verify_duck.conn.execute("SELECT table_name FROM duckdb_tables() WHERE internal = false").fetchall()}
                if recreated_tables != {t[0] for t in cat_tables}:
                    raise AuditError("export_row_mismatch", 4, ("schema_ddl_catalog_mismatch",))

        sqlite_tables_list: list[str] = []
        sqlite_path = None
        if model_sqlite:
            sqlite_path = physical / "data_model.sqlite"
            with closing(connect_output(sqlite_path, limits)) as sq_db:
                for tname in list(step_tables):
                    q_t = quote_ident(tname)
                    tbl_info = duck.conn.execute(f"PRAGMA table_info({q_t})").fetchall()
                    all_c = [row[1] for row in tbl_info]
                    col_ddl = ", ".join(
                        f"{quote_ident(c)} INTEGER" if c in ("_source_row", "_row_present") else f"{quote_ident(c)} TEXT"
                        for c in all_c
                    )
                    sq_db.execute(f"CREATE TABLE {q_t} ({col_ddl})")
                    rows_data = duck.conn.execute(f"SELECT {', '.join(quote_ident(c) for c in all_c)} FROM {q_t}").fetchall()
                    if rows_data:
                        ph = ", ".join("?" for _ in all_c)
                        clean_rows = [
                            tuple(str(v) if isinstance(v, Decimal) else v for v in r)
                            for r in rows_data
                        ]
                        sq_db.executemany(f"INSERT INTO {q_t} VALUES ({ph})", clean_rows)
                    sqlite_tables_list.append(tname)
                sq_db.commit()

    if duck_tmp.exists():
        import shutil
        shutil.rmtree(duck_tmp, ignore_errors=True)

    (physical / "schema.sql").write_text(executable_schema_sql, encoding="utf-8")
    (physical / "execution_log.sql").write_text(";\n".join(ddl_log) + ";\n" if ddl_log else "", encoding="utf-8")
    if validated_plan.get("approved_plan_snapshot") is not None:
        json_file(physical / "approved_plan_snapshot.json", validated_plan["approved_plan_snapshot"])

    advice = getattr(result, "schema_advice", None)
    recommended_not_mat: dict[str, list[str]] = {"tables": [], "views": [], "indexes": []}
    physical_table_names = [t[0] for t in cat_tables]
    physical_view_names = [v[0] for v in cat_views]
    physical_index_names = [ix[0] for ix in cat_indexes]
    if advice is not None:
        p_tset = set(physical_table_names)
        p_vset = set(physical_view_names)
        p_iset = set(physical_index_names)
        recommended_not_mat["tables"] = [t["table_name"] for t in getattr(advice, "tables", ()) if t["table_name"] not in p_tset]
        recommended_not_mat["views"] = [v["view_name"] for v in getattr(advice, "views", ()) if v["view_name"] not in p_vset]
        recommended_not_mat["indexes"] = [ix["index_name"] for ix in getattr(advice, "indexes", ()) if ix["index_name"] not in p_iset]

    duck_cols_catalog: dict[str, list[dict[str, str]]] = {}
    with DuckDBEngine(duck_path, threads=1, memory_limit_mb=128, read_only=True) as ro_duck:
        for tn, cn, dt in ro_duck.conn.execute(
            "SELECT table_name, column_name, data_type FROM duckdb_columns() WHERE internal = false ORDER BY table_name, column_index"
        ).fetchall():
            duck_cols_catalog.setdefault(tn, []).append({"column_name": cn, "data_type": dt})

    duckdb_sha256 = file_sha256(duck_path)
    sqlite_sha256 = file_sha256(sqlite_path) if (sqlite_path is not None and sqlite_path.is_file()) else None
    schema_sql_sha256 = hashlib.sha256(executable_schema_sql.encode("utf-8")).hexdigest()

    physical_catalog_reconciliation = {
        "schema_sql_validated_in_fresh_duckdb": bool(ddl_stmts),
        "schema_sql_sha256": schema_sql_sha256,
        "duckdb_sha256": duckdb_sha256,
        "sqlite_sha256": sqlite_sha256,
        "physically_created_objects": {
            "duckdb_tables": physical_table_names,
            "duckdb_columns": duck_cols_catalog,
            "duckdb_views": physical_view_names,
            "duckdb_indexes": physical_index_names,
            "sqlite_tables": sorted(sqlite_tables_list),
            "sqlite_matches_step_tables": (set(sqlite_tables_list) == set(step_tables)) if model_sqlite else None,
        },
        "recommended_not_materialized_objects": recommended_not_mat,
        "constraint_distinction": {
            "source_row_primary_key": "_source_row BIGINT PRIMARY KEY enforced on materialized base region tables",
            "business_key_constraints": key_constraints_detail,
            "foreign_key_enforcement_note": "FK validations verify data inclusion and target uniqueness analytically; DuckDB tables store validation results without cross-table physical FK triggers.",
        },
    }

    json_file(physical / "data_dictionary.json", data_dictionary)
    json_file(physical / "transformation_lineage.json", {
        "schema": PLAN_SCHEMA_V2,
        "versions": version_info(),
        "run_id": effective_run_id,
        "source_sha256": validated_plan["source_sha256"],
        "approved_plan_sha256": validated_plan.get("approved_plan_sha256", ""),
        "approved_plan_file_sha256": validated_plan.get("approved_plan_file_sha256", ""),
        "approved_plan_canonical_sha256": validated_plan.get("approved_plan_canonical_sha256", ""),
        "authorization_scope": auth_scope_record,
        "model_style": validated_plan["model_style"],
        "steps": lineage_records,
    })
    model_val = {
        "schema": PLAN_SCHEMA_V2,
        "versions": version_info(),
        "run_id": effective_run_id,
        "source_sha256": validated_plan["source_sha256"],
        "approved_plan_sha256": validated_plan.get("approved_plan_sha256", ""),
        "approved_plan_file_sha256": validated_plan.get("approved_plan_file_sha256", ""),
        "approved_plan_canonical_sha256": validated_plan.get("approved_plan_canonical_sha256", ""),
        "approved_plan_snapshot_file": "model/approved_plan_snapshot.json",
        "authorization_scope": auth_scope_record,
        "status": "verified",
        "plan_approval_verified": True,
        "business_signoff_inferred_from_execution": False,
        "business_approved_model": True,
        "duckdb_file": "model/data_model.duckdb",
        "duckdb_sha256": duckdb_sha256,
        "sqlite_file": "model/data_model.sqlite" if model_sqlite else None,
        "sqlite_sha256": sqlite_sha256,
        "schema_ddl_file": "model/schema.sql",
        "schema_ddl_sha256": schema_sql_sha256,
        "execution_log_file": "model/execution_log.sql",
        "type_conversions": type_conversions,
        "key_constraints": key_constraints_detail,
        "fk_validations": fk_validations,
        "physical_catalog_reconciliation": physical_catalog_reconciliation,
        "model_coverage": getattr(advice, "model_coverage", {}) if advice is not None else {},
        "checks": validation_records,
    }
    json_file(physical / "model_validation.json", model_val)

    if advice is not None:
        (docs / "as_is_erd.svg").write_text(render_as_is_svg(result, advice), encoding="utf-8")
        (docs / "to_be_erd.svg").write_text(render_to_be_svg(result, advice), encoding="utf-8")
        (docs / "as_is.mmd").write_text(render_as_is_mermaid(result, advice), encoding="utf-8")
        (docs / "to_be_erd.mmd").write_text(
            render_to_be_mermaid(result, advice, materialized_tables=set(physical_table_names)),
            encoding="utf-8",
        )
        (docs / "erd.mmd").write_text(
            render_mermaid_erd(result, advice, materialized_tables=set(physical_table_names)),
            encoding="utf-8",
        )

    return model_val
