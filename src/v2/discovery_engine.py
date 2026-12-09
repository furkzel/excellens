"""Two-stage Workbook Relational Discovery: Stage 1 bounded candidate generation + Stage 2 DuckDB exact verification."""
from decimal import Decimal, InvalidOperation
from itertools import combinations
from typing import Any

from src.capabilities import CapabilityState
from src.contracts import CancellationToken
from src.intelligence import DEFAULT_LEXICON, FORMULA_OR_UNKNOWN, conflict, jaccard, tokens
from src.v2.relational import ExactRelationalVerifier

MAX_KEY_CANDIDATES = 48
MAX_COMPOSITE_KEY_CANDIDATES = 36
MAX_FK_CANDIDATES = 64
MAX_COMPOSITE_FK_CANDIDATES = 24
MAX_FD_CANDIDATES = 96


def canonical_stage_token(
    kind: str,
    raw_val: str | None,
    val: object,
    fmt_id: int | None,
    has_formula: bool = False,
) -> str | None:
    """Encode cell value into a collision-free, type-tagged string preserving exact financial/string semantics."""
    if has_formula or kind == "blank" or kind in FORMULA_OR_UNKNOWN:
        return None
    if kind == "text":
        if val is None:
            return None
        s = str(val)
        return ("t\x00" + s) if s.strip() else None
    if kind == "boolean":
        return "b\x001" if bool(val) else "b\x000"
    if kind in ("date", "date_serial", "date_fictitious"):
        if raw_val is not None:
            return f"d\x00{raw_val}"
        return f"d\x00{val}" if val is not None else None
    if kind in ("currency", "percent"):
        raw = raw_val if raw_val is not None else (str(val) if val is not None else None)
        if raw is None:
            return None
        try:
            norm = str(Decimal(raw).normalize())
        except (InvalidOperation, TypeError):
            norm = raw
        if norm == "-0":
            norm = "0"
        return f"{kind[0]}\x00{fmt_id}\x00{norm}"
    if kind == "number":
        raw = raw_val if raw_val is not None else (str(val) if val is not None else None)
        if raw is None:
            return None
        if raw and raw.isdigit() and (len(raw) == 1 or raw[0] != "0"):
            return "n\x00" + raw
        try:
            d = Decimal(raw)
            if not d.is_finite():
                return None
            norm = "0" if d == 0 else format(d.normalize(), "f") if "E" not in str(d.normalize()) else str(d.normalize())
            if "." in norm:
                norm = norm.rstrip("0").rstrip(".")
            if norm == "-0":
                norm = "0"
            return "n\x00" + norm
        except (InvalidOperation, TypeError):
            return None
    return None


def _col_name(idx: int) -> str:
    return f"C{idx + 1:03}"


def _header_role_hint(label: str) -> str:
    words = tokens(label)
    id_words = tokens(DEFAULT_LEXICON["identifier"])
    if words & id_words:
        return "identifier"
    dim_words = tokens(DEFAULT_LEXICON["dimension"])
    if words & dim_words:
        return "dimension"
    meas_words = tokens(DEFAULT_LEXICON["numeric_measure"]) | tokens(DEFAULT_LEXICON["currency_amount"]) | tokens(DEFAULT_LEXICON["percentage_rate"])
    if words & meas_words:
        return "measure"
    return "attribute"


def _candidate_key_columns(region: Any) -> list[int]:
    cols: list[int] = []
    for idx in range(region.width):
        c_role = region.columns[idx].role if idx < len(region.columns) else "unknown"
        lbl = region.labels[idx] if idx < len(region.labels) else ""
        hint = _header_role_hint(lbl)
        if c_role in ("identifier", "dimension") or hint in ("identifier", "dimension"):
            cols.append(idx)
    if not cols and region.rows >= 2 and region.width <= 8:
        cols.extend(range(min(3, region.width)))
    return cols


def run_two_stage_discovery(
    result: Any,
    staging_session: Any,
    limits: Any,
    cancellation: CancellationToken | None = None,
) -> dict[str, Any]:
    """Execute Stage 1 candidate generation + Stage 2 DuckDB full-data verification on staged regions."""
    if staging_session is None:
        return {
            "verification_scope": "sampled_memory_only",
            "capability_state": CapabilityState.SAMPLED.value,
            "business_approval": "required",
            "keys": [],
            "composite_keys": [],
            "foreign_keys": [],
            "composite_foreign_keys": [],
            "functional_dependencies": [],
            "omitted_searches": 0,
            "budgets": {},
        }

    staging_session.flush_all_regions()
    staged_meta = staging_session.staged_regions
    eligible = [
        r for r in result.regions
        if r.resolved and r.rows >= 2 and r.alias in staged_meta and not r.formula_count
    ]
    all_staged_regions = [
        r for r in result.regions
        if r.resolved and r.rows >= 2 and r.alias in staged_meta
    ]

    if not all_staged_regions:
        rep = {
            "verification_scope": "none_staged",
            "capability_state": CapabilityState.NOT_EVALUATED.value,
            "business_approval": "required",
            "keys": [],
            "composite_keys": [],
            "foreign_keys": [],
            "composite_foreign_keys": [],
            "functional_dependencies": [],
            "omitted_searches": 0,
            "budgets": {},
        }
        result.relational_report = rep
        return rep

    eng = staging_session.get_duckdb()
    verifier = ExactRelationalVerifier(eng)

    single_keys: list[dict[str, Any]] = []
    comp_keys: list[dict[str, Any]] = []
    fk_results: list[dict[str, Any]] = []
    comp_fk_results: list[dict[str, Any]] = []
    fd_results: list[dict[str, Any]] = []

    omitted = 0
    key_budget = 0
    comp_key_budget = 0
    fk_budget = 0
    comp_fk_budget = 0
    fd_budget = 0

    verified_single_by_reg: dict[str, list[int]] = {}
    verified_comp_by_reg: dict[str, list[tuple[int, int]]] = {}
    key_col_info: dict[str, list[tuple[int, frozenset[str], str]]] = {}

    # Stage 1 + 2a: Single & composite primary key verification on all eligible regions (including small ref/param tables >=2 rows)
    for region in all_staged_regions:
        if cancellation is not None:
            cancellation.check()
        tbl = str(staged_meta[region.alias]["table_name"])
        cand_cols = _candidate_key_columns(region)
        reg_key_cols: list[int] = []
        reg_col_entries: list[tuple[int, frozenset[str], str]] = []

        for idx in cand_cols:
            if key_budget >= MAX_KEY_CANDIDATES:
                omitted += 1
                continue
            key_budget += 1
            cname = _col_name(idx)
            k_res = verifier.verify_single_key_detailed(
                tbl, cname, region_alias=region.alias, cancellation=cancellation
            )
            lbl = region.labels[idx] if idx < len(region.labels) else cname
            k_res["label"] = lbl
            k_res["column_index"] = idx
            k_res["small_table_included"] = region.rows < limits.min_group
            single_keys.append(k_res)
            reg_col_entries.append((idx, tokens(lbl), lbl))
            if k_res["is_unique_key"]:
                reg_key_cols.append(idx)

        verified_single_by_reg[region.alias] = reg_key_cols
        key_col_info[region.alias] = reg_col_entries

        if not reg_key_cols and len(cand_cols) >= 2:
            for left_i, right_i in combinations(cand_cols[:6], 2):
                if comp_key_budget >= MAX_COMPOSITE_KEY_CANDIDATES:
                    omitted += 1
                    continue
                comp_key_budget += 1
                ck_res = verifier.verify_composite_key_detailed(
                    tbl, [_col_name(left_i), _col_name(right_i)],
                    region_alias=region.alias, cancellation=cancellation,
                )
                ck_res["column_indexes"] = [left_i, right_i]
                comp_keys.append(ck_res)
                if ck_res["is_unique_key"]:
                    verified_comp_by_reg.setdefault(region.alias, []).append((left_i, right_i))

        # Stage 1 + 2b: Functional dependency verification on non-unique key/dimension determinants
        if not region.formula_count:
            for det_idx in cand_cols[:10]:
                det_res = next(
                    (k for k in single_keys if k["region"] == region.alias and k["column_index"] == det_idx),
                    None,
                )
                if det_res and (det_res["distinct_count"] <= 1 or det_res["is_unique_key"]):
                    continue
                for dep_idx in range(min(region.width, 12)):
                    if dep_idx == det_idx:
                        continue
                    dep_role = region.columns[dep_idx].role if dep_idx < len(region.columns) else "unknown"
                    if dep_role in ("numeric_measure", "currency_amount", "percentage_rate", "temporal"):
                        continue
                    if fd_budget >= MAX_FD_CANDIDATES:
                        omitted += 1
                        continue
                    fd_budget += 1
                    fd = verifier.verify_functional_dependency_detailed(
                        tbl, [_col_name(det_idx)], _col_name(dep_idx),
                        region_alias=region.alias, cancellation=cancellation,
                    )
                    fd["determinant_index"] = det_idx
                    fd["dependent_index"] = dep_idx
                    fd_results.append(fd)

    # Stage 1 + 2c: Foreign Key & Composite FK full-data verification
    seen_fk_pairs: set[tuple[str, tuple[int, ...], str, tuple[int, ...]]] = set()
    for left_reg, right_reg in combinations(all_staged_regions, 2):
        left_tbl = str(staged_meta[left_reg.alias]["table_name"])
        right_tbl = str(staged_meta[right_reg.alias]["table_name"])
        for li, l_toks, _ in key_col_info.get(left_reg.alias, ()):
            for ri, r_toks, _ in key_col_info.get(right_reg.alias, ()):
                sim = jaccard(l_toks, r_toks)
                if not sim or sim < 0.34 or conflict(l_toks, r_toks):
                    continue
                for src_r, src_tbl, s_i, tgt_r, tgt_tbl, t_i in (
                    (left_reg, left_tbl, li, right_reg, right_tbl, ri),
                    (right_reg, right_tbl, ri, left_reg, left_tbl, li),
                ):
                    if t_i not in verified_single_by_reg.get(tgt_r.alias, ()):
                        # Still test inclusion if target is a candidate business ID with high name match (detect non-unique targets)
                        if sim < 0.8:
                            continue
                    pair_key = (src_r.alias, (s_i,), tgt_r.alias, (t_i,))
                    if pair_key in seen_fk_pairs:
                        continue
                    if fk_budget >= MAX_FK_CANDIDATES:
                        omitted += 1
                        continue
                    seen_fk_pairs.add(pair_key)
                    fk_budget += 1
                    fk = verifier.verify_inclusion_detailed(
                        src_tbl, _col_name(s_i), tgt_tbl, _col_name(t_i),
                        src_region_alias=src_r.alias, tgt_region_alias=tgt_r.alias,
                        cancellation=cancellation,
                    )
                    fk["source_col_index"] = s_i
                    fk["target_col_index"] = t_i
                    fk["name_jaccard"] = round(float(sim), 6)
                    fk_results.append(fk)

        # Bounded composite FK checks when target has a verified 2-col composite PK
        for tgt_r, tgt_tbl, src_r, src_tbl in (
            (right_reg, right_tbl, left_reg, left_tbl),
            (left_reg, left_tbl, right_reg, right_tbl),
        ):
            for t_c1, t_c2 in verified_comp_by_reg.get(tgt_r.alias, ()):
                t_lbl1 = tokens(tgt_r.labels[t_c1] if t_c1 < len(tgt_r.labels) else "")
                t_lbl2 = tokens(tgt_r.labels[t_c2] if t_c2 < len(tgt_r.labels) else "")
                s_cands1 = [si for si, stoks, _ in key_col_info.get(src_r.alias, ()) if (jaccard(stoks, t_lbl1) or 0) >= 0.5]
                s_cands2 = [si for si, stoks, _ in key_col_info.get(src_r.alias, ()) if (jaccard(stoks, t_lbl2) or 0) >= 0.5]
                for s_c1 in s_cands1[:2]:
                    for s_c2 in s_cands2[:2]:
                        if s_c1 == s_c2:
                            continue
                        if comp_fk_budget >= MAX_COMPOSITE_FK_CANDIDATES:
                            omitted += 1
                            continue
                        comp_fk_budget += 1
                        cfk = verifier.verify_inclusion_detailed(
                            src_tbl, [_col_name(s_c1), _col_name(s_c2)],
                            tgt_tbl, [_col_name(t_c1), _col_name(t_c2)],
                            src_region_alias=src_r.alias, tgt_region_alias=tgt_r.alias,
                            cancellation=cancellation,
                        )
                        cfk["source_col_indexes"] = [s_c1, s_c2]
                        cfk["target_col_indexes"] = [t_c1, t_c2]
                        comp_fk_results.append(cfk)

    # Upgrade AnalysisResult joins/proposals/metrics for large (>relation_rows) or exact composite/verified findings
    large_regions_upgraded = any(r.rows > limits.relation_rows for r in all_staged_regions)
    existing_joins = set(result.joins)
    for fk in fk_results:
        s_alias = f"{fk['source_region']}/{fk['source_columns'][0]}"
        t_alias = f"{fk['target_region']}/{fk['target_columns'][0]}"
        if fk["valid_fk_candidate"] and (s_alias, t_alias) not in existing_joins:
            result.joins.append((s_alias, t_alias))
            existing_joins.add((s_alias, t_alias))
            if large_regions_upgraded or fk.get("source_rows", 0) < limits.min_group:
                lbl = f"{s_alias} → {t_alias}"
                result.add("Relationships", lbl, "inclusion", fk["referential_coverage_distinct"], "exact",
                           fk["source_distinct"], "duckdb_full_population_verified")
                result.add("Relationships", lbl, "multiplicity", fk["multiplicity"], "exact", None,
                           "duckdb_full_population_verified")
                result.add("TO-BE", lbl, "possible_fk", fk["multiplicity"], "candidate",
                           fk["source_nonnull_rows"], "confirm_grain_and_business_key")
        elif not fk["valid_fk_candidate"] and fk["orphan_rows"] > 0 and (large_regions_upgraded or fk["source_rows"] >= limits.min_group):
            lbl = f"{s_alias} → {t_alias}"
            result.add("Relationships", lbl, "orphan_rows", fk["orphan_rows"], "exact",
                       fk["source_nonnull_rows"], "referential_integrity_violated_no_fk")

    # Emit exact FD violations & decompose proposals for large tables (>relation_rows)
    if large_regions_upgraded:
        existing_ops = {(op["op"], tuple(op["regions"]), tuple(op["columns"])) for op in result.proposals}
        for k in single_keys:
            if k["is_unique_key"] and k["row_count"] > limits.relation_rows:
                scope = f"{k['region']}/{k['columns'][0]}"
                result.add("Relationships", scope, "single_key", 1, "exact", k["row_count"],
                           "duckdb_full_population_verified_not_business_key")
        for ck in comp_keys:
            if ck["is_unique_key"] and ck["row_count"] > limits.relation_rows:
                result.add("Relationships", ck["region"], "composite_key", "+".join(ck["columns"]),
                           "exact", ck["row_count"], "duckdb_full_population_verified")
        for fd in fd_results:
            if fd["total_rows"] <= limits.relation_rows or fd["group_count"] < 2:
                continue
            scope = f"{fd['region']}/{fd['determinant'][0]} → {fd['region']}/{fd['dependent']}"
            result.add("Relationships", scope, "fd_status",
                       "satisfied" if fd["holds_exact"] else "violations",
                       "exact", fd["evaluated_rows"], "duckdb_full_population_verified")
            if fd["violation_groups"]:
                result.add("Relationships", scope, "fd_violation_groups", fd["violation_groups"],
                           "exact", fd["group_count"], "duckdb_full_population_verified")
                result.add("Relationships", scope, "fd_violation_rows", fd["violation_rows"],
                           "exact", fd["evaluated_rows"], "duckdb_full_population_verified")
            elif fd["null_determinant_rows"] == 0 and fd["null_dependent_rows"] == 0:
                op_key = ("decompose", (fd["region"],), (fd["determinant"][0], fd["dependent"]))
                if op_key not in existing_ops and len(result.proposals) < 180:
                    result.proposals.append({
                        "op": "decompose",
                        "regions": [fd["region"]],
                        "columns": [fd["determinant"][0], fd["dependent"]],
                        "evidence": "duckdb_full_population_fd_verified",
                        "approved": False,
                    })
                    existing_ops.add(op_key)

    rep = {
        "verification_scope": (
            "partial_memory_budget" if getattr(staging_session, "memory_budget_exceeded", False)
            else "full_population_duckdb"
        ),
        "capability_state": (
            CapabilityState.SAMPLED.value if getattr(staging_session, "memory_budget_exceeded", False)
            else CapabilityState.VERIFIED.value
        ),
        "business_approval": "required",
        "small_reference_tables_included": any(r.rows < limits.min_group for r in all_staged_regions),
        "keys": single_keys,
        "composite_keys": comp_keys,
        "foreign_keys": fk_results,
        "composite_foreign_keys": comp_fk_results,
        "functional_dependencies": fd_results,
        "omitted_searches": omitted,
        "budgets": {
            "key_candidates": f"{key_budget}/{MAX_KEY_CANDIDATES}",
            "composite_key_candidates": f"{comp_key_budget}/{MAX_COMPOSITE_KEY_CANDIDATES}",
            "fk_candidates": f"{fk_budget}/{MAX_FK_CANDIDATES}",
            "composite_fk_candidates": f"{comp_fk_budget}/{MAX_COMPOSITE_FK_CANDIDATES}",
            "fd_candidates": f"{fd_budget}/{MAX_FD_CANDIDATES}",
        },
    }
    result.relational_report = rep
    return rep
