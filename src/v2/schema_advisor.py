"""Executable Relational Schema Advisor, AS-IS/TO-BE SVG & Mermaid generators, and Plan v2 drafter."""
from dataclasses import dataclass, field
from html import escape
import re
from typing import Any

from src.capabilities import CapabilityState
from src.exporter import SCHEMA, quote_ident, safe_sql_name
from src.v2.regions import detect_wide_monthly_matrix

PLAN_SCHEMA_V2 = 2


@dataclass(slots=True)
class SchemaAdvice:
    """Structured AS-IS vs TO-BE relational model proposal separating layers and verification state."""

    model_style: str  # "conservative_relational" | "star_schema_candidate"
    model_layers: dict[str, Any]
    tables: list[dict[str, Any]]
    foreign_keys: list[dict[str, Any]]
    rejected_foreign_keys: list[dict[str, Any]]
    views: list[dict[str, Any]]
    indexes: list[dict[str, Any]]
    recommendations: list[dict[str, Any]]
    plan_v2_draft: dict[str, Any] = field(default_factory=dict)
    fd_equivalence_groups: list[dict[str, Any]] = field(default_factory=list)
    model_coverage: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "model_style": self.model_style,
            "model_layers": self.model_layers,
            "tables": self.tables,
            "foreign_keys": self.foreign_keys,
            "rejected_foreign_keys": self.rejected_foreign_keys,
            "views": self.views,
            "indexes": self.indexes,
            "fd_equivalence_groups": self.fd_equivalence_groups,
            "model_coverage": self.model_coverage,
            "recommendations": self.recommendations,
        }


def _display_name(result: Any, alias: str, fallback: str = "") -> str:
    if getattr(result, "report_policy", "redacted") == "internal":
        return result.aliases.get(alias) or fallback or alias
    return alias


def _proposed_table_name(result: Any, region: Any, used: set[str], prefix: str = "t") -> str:
    if getattr(result, "report_policy", "redacted") == "internal":
        sheet_label = result.aliases.get(region.sheet, region.sheet)
        raw = region.name or f"{sheet_label}_{region.alias}"
    else:
        raw = f"{prefix}_{region.alias.replace('/', '_')}"
    return safe_sql_name(raw, used, f"{prefix}_{region.alias.replace('/', '_')}")


def _proposed_col_name(result: Any, region: Any, idx: int, used: set[str]) -> str:
    c_alias = f"{region.alias}/C{idx + 1:03}"
    if getattr(result, "report_policy", "redacted") == "internal":
        raw = result.aliases.get(c_alias) or (region.labels[idx] if idx < len(region.labels) else f"c_{idx + 1:03}")
    else:
        raw = f"c_{idx + 1:03}"
    return safe_sql_name(raw, used, f"c_{idx + 1:03}")


def _sql_type_for_column(region: Any, idx: int) -> tuple[str, str]:
    """Return conservative exact SQL type and policy string (never DOUBLE)."""
    col_role = region.columns[idx].role if idx < len(region.columns) else "unknown"
    kinds = region.columns[idx].kinds if idx < len(region.columns) else {}
    primary = next(iter(kinds), None) if len(kinds) == 1 else None
    if col_role in ("currency_amount",) or primary == "currency":
        return "VARCHAR", "exact_decimal_text"
    if col_role == "percentage_rate" or primary == "percent":
        return "VARCHAR", "exact_decimal_text"
    if col_role == "numeric_measure" or primary == "number":
        return "DECIMAL(38, 10)", "exact_decimal_or_varchar"
    if col_role == "temporal" or primary in ("date", "date_serial"):
        return "VARCHAR", "iso_date_text"
    if col_role == "boolean" or primary == "boolean":
        return "TINYINT", "boolean_integer"
    return "VARCHAR", "text"


def advise_schema(
    result: Any,
    source_hash: str = "",
    *,
    inventory: Any = None,
    lineage: Any = None,
) -> SchemaAdvice:
    """Build conservative or star-supported relational model proposal + schema v2 DAG draft."""
    rel_rep = getattr(result, "relational_report", None) or {}
    verified_single: dict[str, list[str]] = {}
    verified_comp: dict[str, list[list[str]]] = {}
    for k in rel_rep.get("keys", ()):
        if k.get("is_unique_key"):
            verified_single.setdefault(str(k["region"]), []).extend(k["columns"])
    for ck in rel_rep.get("composite_keys", ()):
        if ck.get("is_unique_key"):
            verified_comp.setdefault(str(ck["region"]), []).append(list(ck["columns"]))

    resolved = [r for r in result.regions if r.resolved and r.rows]
    used_tables = {"_analytical_mapping", "_transformation_lineage"}
    region_to_table: dict[str, dict[str, Any]] = {}
    rename_step_by_region: dict[str, str] = {}
    tables_out: list[dict[str, Any]] = []
    recommendations: list[dict[str, Any]] = []
    views_out: list[dict[str, Any]] = []
    indexes_out: list[dict[str, Any]] = []
    plan_steps: list[dict[str, Any]] = []

    reg_classes = getattr(result, "region_classifications", {}) or {}
    fact_count = 0
    dim_count = 0

    for reg in resolved:
        rc = reg_classes.get(reg.alias)
        semantic_role = rc.primary_role if rc is not None else (
            "fact_table" if reg.role == "fact"
            else "dimension_table" if reg.role == "dimension"
            else "mapping_table" if reg.role == "mapping"
            else "reference_table" if reg.role == "reference"
            else "calculation" if reg.role in ("calculation", "KPI_report")
            else "unknown"
        )
        if semantic_role == "fact_table":
            fact_count += 1
        elif semantic_role in ("dimension_table", "reference_table", "parameter_table"):
            dim_count += 1

        t_name = _proposed_table_name(result, reg, used_tables)
        used_cols = {"_source_region", "_source_row", "_row_present"}
        cols_meta: list[dict[str, Any]] = []
        col_map: dict[str, str] = {}
        single_key_entries: list[tuple[int, str, str, int]] = []
        pk_candidates: list[list[str]] = []
        v_single = verified_single.get(reg.alias, [])
        v_comp = verified_comp.get(reg.alias, [])

        for idx in range(reg.width):
            c_id = f"C{idx + 1:03}"
            c_sql = _proposed_col_name(result, reg, idx, used_cols)
            col_map[c_id] = c_sql
            sql_t, pol = _sql_type_for_column(reg, idx)
            c_role = reg.columns[idx].role if idx < len(reg.columns) else "unknown"
            is_uniq = c_id in v_single
            cols_meta.append({
                "source_col_id": c_id,
                "source_alias": f"{reg.alias}/{c_id}",
                "sql_name": c_sql,
                "sql_type": sql_t,
                "type_policy": pol,
                "semantic_role": c_role,
                "verified_unique_in_snapshot": is_uniq,
                "is_pk": False,
                "is_candidate_key": is_uniq,
            })
            if is_uniq:
                prio = 0 if c_role == "identifier" else (1 if idx == 0 else 2)
                single_key_entries.append((prio, c_id, c_sql, idx))
        single_key_entries.sort(key=lambda item: (item[0], item[3]))
        for _, _, c_sql, _ in single_key_entries:
            pk_candidates.append([c_sql])
        for comp in v_comp:
            pk_candidates.append([col_map.get(cid, cid) for cid in comp])

        selected_pk = pk_candidates[0] if pk_candidates else []
        for col_entry in cols_meta:
            col_entry["is_pk"] = col_entry["sql_name"] in selected_pk
            col_entry["is_candidate_key"] = any(col_entry["sql_name"] in ck for ck in pk_candidates)

        # Intended row grain explanation (never conflating single-snapshot uniqueness with longitudinal PK)
        if selected_pk:
            grain_desc = f"one_row_per_{'+'.join(selected_pk)}"
        else:
            grain_desc = f"source_row_grain_{reg.alias}"

        t_rec = {
            "source_region": reg.alias,
            "sheet_alias": reg.sheet,
            "table_name": t_name,
            "semantic_role": semantic_role,
            "row_count": reg.rows,
            "has_formulas": bool(reg.formula_count),
            "wide_monthly_matrix": "wide_monthly_matrix" in reg.flags,
            "intended_grain": grain_desc,
            "grain_requires_confirmation": True,
            "primary_key": selected_pk,
            "candidate_keys": pk_candidates,
            "alternative_candidate_keys": pk_candidates[1:],
            "uniqueness_scope": "single_snapshot_observed" if pk_candidates else "unverified_or_non_unique",
            "longitudinal_uniqueness_verified": False,
            "verification_state": (
                CapabilityState.VERIFIED.value if reg.alias in verified_single or reg.alias in verified_comp
                else CapabilityState.SAMPLED.value if reg.coverage == "sampled"
                else CapabilityState.INFERRED.value
            ),
            "columns": cols_meta,
        }
        tables_out.append(t_rec)
        region_to_table[reg.alias] = t_rec

        # Rename baseline step in v2 draft
        if not reg.formula_count:
            ren_step_id = f"step_{len(plan_steps) + 1:03}"
            rename_step_by_region[reg.alias] = ren_step_id
            plan_steps.append({
                "step_id": ren_step_id,
                "op": "rename",
                "regions": [reg.alias],
                "output_name": t_name,
                "column_names": {c["source_col_id"]: c["sql_name"] for c in cols_meta},
                "depends_on": [],
                "lossy": False,
                "approved": False,
            })

            # Validate selected primary key in physical step
            if single_key_entries:
                best_cid = single_key_entries[0][1]
                plan_steps.append({
                    "step_id": f"step_{len(plan_steps) + 1:03}",
                    "op": "validate_key",
                    "regions": [reg.alias],
                    "input_table": t_name,
                    "output_name": safe_sql_name(f"{t_name}_pk_check", used_tables, f"pk_{len(plan_steps)+1}"),
                    "columns": [best_cid],
                    "depends_on": [ren_step_id],
                    "lossy": False,
                    "approved": False,
                })
            elif v_comp:
                plan_steps.append({
                    "step_id": f"step_{len(plan_steps) + 1:03}",
                    "op": "validate_key",
                    "regions": [reg.alias],
                    "input_table": t_name,
                    "output_name": safe_sql_name(f"{t_name}_pk_check", used_tables, f"pk_{len(plan_steps)+1}"),
                    "columns": list(v_comp[0]),
                    "depends_on": [ren_step_id],
                    "lossy": False,
                    "approved": False,
                })

        # Static formula region -> SQL view recommendation (clearly separated from cached workbook values)
        if reg.formula_count:
            view_name = safe_sql_name(f"v_{t_name}_calc", used_tables, f"v_{reg.alias.replace('/', '_')}")
            sel_cols = ", ".join(quote_ident(c["sql_name"]) for c in cols_meta[:8])
            views_out.append({
                "view_name": view_name,
                "source_region": reg.alias,
                "ddl": f"CREATE OR REPLACE VIEW {quote_ident(view_name)} AS SELECT \"_source_row\", {sel_cols} FROM {quote_ident(t_name)}",
                "purpose": "preserve_calculated_outputs_separate_from_raw_inputs",
                "formula_semantics": "cached_workbook_values_projection_not_formula_reimplementation",
                "is_equivalent_formula_translation": False,
                "cache_freshness": "unknown",
                "requires_allow_formula_data_for_materialization": True,
            })
            recommendations.append({
                "source_object": reg.alias,
                "evidence": f"{reg.formula_count} passive formula cells across {reg.rows} rows",
                "verification_state": CapabilityState.INFERRED.value,
                "expected_benefit": "Express deterministic workbook formulas as declarative SQL view without storing stale evaluated values as source facts",
                "risk": "low_if_all_references_static_high_if_volatile_or_dynamic",
                "requires_user_approval": True,
                "proposed_transformation": {"op": "sql_view", "view_name": view_name},
                "validation_strategy": "compare_view_sample_against_cached_workbook_values",
            })

        # Wide monthly matrix -> unpivot recommendation & v2 draft step
        if "wide_monthly_matrix" in reg.flags and not reg.formula_count:
            is_wm, start_m, period_lbls = detect_wide_monthly_matrix(reg.labels)
            if is_wm and start_m >= 1:
                id_cols = [f"C{i + 1:03}" for i in range(start_m)]
                val_cols = [f"C{i + 1:03}" for i in range(start_m, reg.width)]
                step_id = f"step_{len(plan_steps) + 1:03}"
                unp_tbl = safe_sql_name(f"{t_name}_long", used_tables, f"{t_name}_unpivoted")
                prev_dep = next((s["step_id"] for s in plan_steps if s.get("output_name") == t_name and s["op"] == "rename"), None)
                plan_steps.append({
                    "step_id": step_id,
                    "op": "unpivot",
                    "regions": [reg.alias],
                    "input_table": t_name if prev_dep else None,
                    "output_name": unp_tbl,
                    "id_columns": id_cols,
                    "value_columns": val_cols,
                    "period_labels": [reg.labels[i] if i < len(reg.labels) else f"P{i+1}" for i in range(start_m, reg.width)],
                    "key_column_name": "period_label",
                    "value_column_name": "metric_value",
                    "depends_on": [prev_dep] if prev_dep else [],
                    "lossy": False,
                    "approved": False,
                })
                recommendations.append({
                    "source_object": reg.alias,
                    "evidence": f"{len(period_lbls)} sequential period columns starting at C{start_m + 1:03}",
                    "verification_state": CapabilityState.INFERRED.value,
                    "expected_benefit": "Normalize wide monthly crosstab into tidy long grain (entity + period + value) for time-series analytics",
                    "risk": "low_lossless_when_numeric_totals_reconciled",
                    "requires_user_approval": True,
                    "proposed_transformation": {"op": "unpivot", "output_name": unp_tbl, "value_columns": val_cols},
                    "validation_strategy": "verify_row_count_equals_rows_times_periods_and_exact_decimal_total",
                })

    # Foreign Keys & Rejected FK Candidates
    fk_out: list[dict[str, Any]] = []
    rejected_fk_out: list[dict[str, Any]] = []
    verified_joins = 0

    for fk in rel_rep.get("foreign_keys", ()):
        s_reg = fk["source_region"]
        t_reg = fk["target_region"]
        s_tbl = region_to_table.get(s_reg, {}).get("table_name", s_reg)
        t_tbl = region_to_table.get(t_reg, {}).get("table_name", t_reg)
        s_cid = fk["source_columns"][0]
        t_cid = fk["target_columns"][0]
        s_cols_meta = region_to_table.get(s_reg, {}).get("columns", ())
        t_cols_meta = region_to_table.get(t_reg, {}).get("columns", ())
        s_cname = next((c["sql_name"] for c in s_cols_meta if c["source_col_id"] == s_cid), s_cid)
        t_cname = next((c["sql_name"] for c in t_cols_meta if c["source_col_id"] == t_cid), t_cid)

        entry = {
            "source_region": s_reg,
            "source_table": s_tbl,
            "source_columns": [s_cname],
            "source_col_ids": [s_cid],
            "target_region": t_reg,
            "target_table": t_tbl,
            "target_columns": [t_cname],
            "target_col_ids": [t_cid],
            "multiplicity": fk["multiplicity"],
            "orphan_rows": fk["orphan_rows"],
            "target_is_unique": fk["target_is_unique"],
            "join_expansion_risk": fk["join_expansion_risk"],
            "verification_state": fk["capability"],
            "observation_state": "full_population_verified" if fk["capability"] == CapabilityState.VERIFIED.value else "observed_candidate",
            "business_approval_state": "pending_business_approval",
            "enforcement_state": "validation_only_analytical",
            "business_approved": False,
        }
        if fk["valid_fk_candidate"]:
            verified_joins += 1
            fk_out.append(entry)
            if s_reg in rename_step_by_region and t_reg in rename_step_by_region:
                plan_steps.append({
                    "step_id": f"step_{len(plan_steps) + 1:03}",
                    "op": "validate_fk",
                    "regions": [s_reg, t_reg],
                    "source_columns": [s_cname],
                    "target_columns": [t_cname],
                    "output_name": safe_sql_name(f"fk_{s_tbl}_{s_cname}_{t_tbl}", used_tables, f"fk_{len(plan_steps)+1}"),
                    "depends_on": [rename_step_by_region[s_reg], rename_step_by_region[t_reg]],
                    "enforcement_state": "validation_only_analytical",
                    "lossy": False,
                    "approved": False,
                })
            recommendations.append({
                "source_object": f"{s_reg}/{s_cid} -> {t_reg}/{t_cid}",
                "evidence": f"100% inclusion across {fk['source_nonnull_rows']} non-null rows; target unique={fk['target_is_unique']}; multiplicity={fk['multiplicity']}",
                "verification_state": fk["capability"],
                "expected_benefit": f"Validate referential relationship {s_tbl}.{s_cname} -> {t_tbl}.{t_cname} (analytical validation; DuckDB does not enforce cross-table FK triggers by default)",
                "risk": "low_statistically_verified_requires_business_owner_confirmation",
                "requires_user_approval": True,
                "proposed_transformation": {"op": "validate_fk", "source_region": s_reg, "target_region": t_reg, "source_columns": [s_cname], "target_columns": [t_cname]},
                "validation_strategy": "duckdb_anti_join_zero_orphans_and_unique_target",
            })
            if fk["source_rows"] >= 20:
                indexes_out.append({
                    "index_name": safe_sql_name(f"idx_{s_tbl}_{s_cname}", used_tables, f"idx_{len(indexes_out)+1}"),
                    "table": s_tbl,
                    "columns": [s_cname],
                    "justification": f"Verified FK lookup index on {fk['source_rows']}-row table",
                })
        else:
            rejected_fk_out.append(entry)

    for cfk in rel_rep.get("composite_foreign_keys", ()):
        s_reg = cfk["source_region"]
        t_reg = cfk["target_region"]
        s_tbl = region_to_table.get(s_reg, {}).get("table_name", s_reg)
        t_tbl = region_to_table.get(t_reg, {}).get("table_name", t_reg)
        s_cols_meta = region_to_table.get(s_reg, {}).get("columns", ())
        t_cols_meta = region_to_table.get(t_reg, {}).get("columns", ())
        s_cnames = [next((c["sql_name"] for c in s_cols_meta if c["source_col_id"] == cid), cid) for cid in cfk["source_columns"]]
        t_cnames = [next((c["sql_name"] for c in t_cols_meta if c["source_col_id"] == cid), cid) for cid in cfk["target_columns"]]
        entry = {
            "source_region": s_reg,
            "source_table": s_tbl,
            "source_columns": s_cnames,
            "source_col_ids": list(cfk["source_columns"]),
            "target_region": t_reg,
            "target_table": t_tbl,
            "target_columns": t_cnames,
            "target_col_ids": list(cfk["target_columns"]),
            "multiplicity": cfk["multiplicity"],
            "orphan_rows": cfk["orphan_rows"],
            "target_is_unique": cfk["target_is_unique"],
            "join_expansion_risk": cfk["join_expansion_risk"],
            "verification_state": cfk["capability"],
            "observation_state": "full_population_verified" if cfk["capability"] == CapabilityState.VERIFIED.value else "observed_candidate",
            "business_approval_state": "pending_business_approval",
            "enforcement_state": "validation_only_analytical",
            "business_approved": False,
        }
        if cfk["valid_fk_candidate"]:
            verified_joins += 1
            fk_out.append(entry)
            if s_reg in rename_step_by_region and t_reg in rename_step_by_region:
                plan_steps.append({
                    "step_id": f"step_{len(plan_steps) + 1:03}",
                    "op": "validate_fk",
                    "regions": [s_reg, t_reg],
                    "source_columns": s_cnames,
                    "target_columns": t_cnames,
                    "output_name": safe_sql_name(f"fk_{s_tbl}_{t_tbl}_comp", used_tables, f"fkc_{len(plan_steps)+1}"),
                    "depends_on": [rename_step_by_region[s_reg], rename_step_by_region[t_reg]],
                    "enforcement_state": "validation_only_analytical",
                    "lossy": False,
                    "approved": False,
                })
        else:
            rejected_fk_out.append(entry)

    # Functional dependency decompositions: group reciprocal/overlapping FDs before emitting plan steps
    fd_ops = [op for op in result.proposals if op.get("op") == "decompose"]
    fd_ops_by_reg: dict[str, list[dict[str, Any]]] = {}
    for op in fd_ops:
        fd_ops_by_reg.setdefault(op["regions"][0], []).append(op)

    fd_equivalence_groups: list[dict[str, Any]] = []
    for r_alias, ops_list in sorted(fd_ops_by_reg.items()):
        t_rec = region_to_table.get(r_alias)
        if not t_rec:
            continue
        # Partition into connected components where FDs share at least one column (reciprocal or overlapping)
        visited = [False] * len(ops_list)
        for i in range(len(ops_list)):
            if visited[i]:
                continue
            comp_indices = [i]
            visited[i] = True
            queue = [i]
            while queue:
                cur = queue.pop(0)
                cur_cols = set(ops_list[cur]["columns"])
                for j in range(len(ops_list)):
                    if not visited[j] and (cur_cols & set(ops_list[j]["columns"])):
                        visited[j] = True
                        comp_indices.append(j)
                        queue.append(j)
            group_ops = [ops_list[idx] for idx in comp_indices]
            group_id = f"fdgrp_{r_alias.replace('/', '_').lower()}_{len(fd_equivalence_groups) + 1}"
            primary_op = group_ops[0]
            alternatives = [
                {"determinant": op["columns"][0], "dependent": op["columns"][1], "proposed_op": op}
                for op in group_ops
            ]
            fd_equivalence_groups.append({
                "conflict_group_id": group_id,
                "source_region": r_alias,
                "table_name": t_rec["table_name"],
                "overlapping_or_reciprocal": len(group_ops) > 1,
                "primary_candidate": {"determinant": primary_op["columns"][0], "dependent": primary_op["columns"][1]},
                "alternatives": alternatives,
                "permanent_business_constraint": False,
                "verification_scope": "single_population_verified",
                "requires_human_selection": len(group_ops) > 1,
            })
            det_hint = str(primary_op["columns"][0]).lower()
            dec_out = safe_sql_name(
                f"{t_rec['table_name']}_dec_{det_hint}",
                used_tables,
                f"dec_{len(plan_steps) + 1}",
            )
            prev_dep = rename_step_by_region.get(r_alias)
            plan_steps.append({
                "step_id": f"step_{len(plan_steps) + 1:03}",
                "op": "decompose",
                "regions": [r_alias],
                "input_table": t_rec["table_name"] if prev_dep else None,
                "output_name": dec_out,
                "columns": list(primary_op["columns"]),
                "conflict_group_id": group_id,
                "alternative_decompositions": [op["columns"] for op in group_ops[1:]],
                "permanent_business_constraint": False,
                "verification_scope": "single_population_verified",
                "depends_on": [prev_dep] if prev_dep else [],
                "lossy": False,
                "approved": False,
            })
            rec_note = (
                f"Verified 0-violation functional dependency {primary_op['columns'][0]} -> {primary_op['columns'][1]}"
                + (f" (grouped with {len(group_ops) - 1} reciprocal/overlapping alternative(s) under {group_id})" if len(group_ops) > 1 else "")
            )
            recommendations.append({
                "source_object": r_alias,
                "evidence": rec_note,
                "verification_state": t_rec["verification_state"],
                "expected_benefit": f"Extract normalized dimension table for {primary_op['columns'][1]} preserving lossless join; single-population FD is not automatically a permanent rule",
                "risk": "low_verified_bag_semantics_required",
                "requires_user_approval": True,
                "proposed_transformation": primary_op,
                "conflict_group_id": group_id,
                "alternatives": alternatives,
                "validation_strategy": "bag_semantics_except_all_rejoin_and_financial_decimal_sum_check",
            })

    for op in result.proposals:
        if op["op"] == "append":
            app_out = safe_sql_name(
                f"consolidated_{op['regions'][0].replace('/', '_').lower()}",
                used_tables,
                f"app_{len(plan_steps) + 1}",
            )
            plan_steps.append({
                "step_id": f"step_{len(plan_steps) + 1:03}",
                "op": "append",
                "regions": list(op["regions"]),
                "output_name": app_out,
                "columns": [],
                "depends_on": [rename_step_by_region[r] for r in op["regions"] if r in rename_step_by_region],
                "lossy": False,
                "approved": False,
            })

    # Reconcile model coverage boundaries explicitly (Section 4.7)
    unresolved_regions = [r.alias for r in result.regions if not r.resolved or not r.rows]
    formula_regions = [r.alias for r in resolved if r.formula_count]
    inv_objs = getattr(getattr(result, "inventory", None), "objects", ()) or ()
    restricted_objs = [o.object_id for o in inv_objs if o.status == "restricted"]
    unsupported_objs = [o.object_id for o in inv_objs if o.status in ("detected_only", "unresolved")]
    model_coverage = {
        "proposed_tables": len(tables_out),
        "non_formula_materializable_tables": sum(1 for t in tables_out if not t["has_formulas"]),
        "formula_excluded_by_default_tables": [region_to_table[a]["table_name"] for a in formula_regions if a in region_to_table],
        "proposed_views": len(views_out),
        "omitted_unresolved_regions": unresolved_regions,
        "restricted_objects": restricted_objs,
        "unsupported_or_unresolved_objects": unsupported_objs,
    }

    # Decide conservative_relational vs star_schema_candidate without forcing star on every workbook
    model_style = (
        "star_schema_candidate"
        if (fact_count >= 1 and dim_count >= 1 and verified_joins >= 1)
        else "conservative_relational"
    )

    model_layers = {
        "source_layout": {"sheets": len(getattr(result, "sheet_classifications", {}) or {}), "regions": len(result.regions)},
        "canonical_extracted_data": "tables.sqlite (lossless JSON + exact raw numeric/text coordinates)",
        "proposed_relational_model": {"style": model_style, "tables": len(tables_out), "views": len(views_out), "verified_fks": len(fk_out)},
        "verified_physical_model": {"status": "not_built_pending_user_approval"},
        "business_approved_model": {"approved": False},
    }

    draft_v2 = {
        "schema": PLAN_SCHEMA_V2,
        "source_sha256": source_hash,
        "report_policy": getattr(result, "report_policy", "redacted"),
        "approved": False,
        "model_style": model_style,
        "regions": [r.geometry() for r in resolved],
        "internal_names": result.aliases if getattr(result, "report_policy", "redacted") == "internal" else {},
        "steps": plan_steps[:180],
    }

    advice = SchemaAdvice(
        model_style=model_style,
        model_layers=model_layers,
        tables=tables_out,
        foreign_keys=fk_out,
        rejected_foreign_keys=rejected_fk_out,
        views=views_out,
        indexes=indexes_out,
        recommendations=recommendations,
        plan_v2_draft=draft_v2,
        fd_equivalence_groups=fd_equivalence_groups,
        model_coverage=model_coverage,
    )
    result.schema_advice = advice
    return advice


def _svg_card(x: int, y: int, w: int, h: int, title: str, subtitle: str, badge: str, fill: str, stroke: str) -> str:
    title_s = escape(title[:26] + "…" if len(title) > 27 else title)
    sub_s = escape(subtitle[:30] + "…" if len(subtitle) > 31 else subtitle)
    badge_s = escape(badge[:18])
    return (
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="7" fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>'
        f'<text x="{x + 10}" y="{y + 19}" font-size="12" font-weight="700" fill="#102838"><title>{escape(title)}</title>{title_s}</text>'
        f'<text x="{x + 10}" y="{y + 35}" font-size="10" fill="#374f5e">{sub_s}</text>'
        f'<text x="{x + w - 10}" y="{y + 18}" font-size="10" font-weight="700" text-anchor="end" fill="#0e5866">{badge_s}</text>'
    )


def render_as_is_svg(result: Any, advice: SchemaAdvice | None = None, lang: str = "en") -> str:
    """Render evidence-backed AS-IS architecture SVG (sheets, regions, formula links, pivots, restricted flags)."""
    resolved = [r for r in result.regions if r.resolved]
    lin = getattr(result, "lineage", None)
    nodes = list(dict.fromkeys([r.alias for r in resolved] + ([r.sheet for r in resolved])))[:18]
    if not nodes:
        nodes = [s_alias for s_alias in sorted(getattr(result, "sheet_classifications", {}) or {})][:12]
    if not nodes:
        return ""

    w_card, h_card = 220, 50
    cols = 3
    rows_cnt = max(1, (len(nodes) + cols - 1) // cols)
    width = 760
    height = 50 + rows_cnt * 95
    pos = {n: (24 + (i % cols) * 245, 24 + (i // cols) * 95) for i, n in enumerate(nodes)}

    parts = [
        f'<svg role="img" aria-label="{escape("AS-IS Architecture Map")}" viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg">',
        '<defs>'
        '<marker id="asis-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        '<path d="M0 0 L10 5 L0 10Z" fill="#217788"/></marker>'
        '<marker id="asis-formula" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">'
        '<path d="M0 0 L10 5 L0 10Z" fill="#b96b17"/></marker>'
        '</defs>',
    ]
    # Structural sheet -> region edges
    for r in resolved:
        if r.sheet in pos and r.alias in pos:
            x1, y1 = pos[r.sheet]
            x2, y2 = pos[r.alias]
            parts.append(
                f'<line x1="{x1 + w_card // 2}" y1="{y1 + h_card}" x2="{x2 + w_card // 2}" y2="{y2}" '
                'stroke="#217788" stroke-width="1.5" marker-end="url(#asis-arrow)"/>'
            )
    # Dashed formula dependency edges
    if lin is not None:
        for re_edge in lin.region_edges[:20]:
            s_node, t_node = re_edge["source"], re_edge["target"]
            if s_node in pos and t_node in pos:
                x1, y1 = pos[s_node]
                x2, y2 = pos[t_node]
                parts.append(
                    f'<line x1="{x1 + w_card}" y1="{y1 + 25}" x2="{x2}" y2="{y2 + 25}" '
                    'stroke="#b96b17" stroke-width="1.5" stroke-dasharray="5,3" marker-end="url(#asis-formula)"/>'
                )

    reg_by_alias = {r.alias: r for r in resolved}
    s_cls = getattr(result, "sheet_classifications", {}) or {}
    r_cls = getattr(result, "region_classifications", {}) or {}
    for n in nodes:
        x, y = pos[n]
        lbl = _display_name(result, n, n)
        if n in reg_by_alias:
            reg = reg_by_alias[n]
            rc = r_cls.get(n)
            role = rc.primary_role if rc else reg.role
            parts.append(_svg_card(x, y, w_card, h_card, lbl, f"{role} · {reg.rows} rows", reg.coverage, "#e6f0f3", "#4f7c8a"))
        else:
            sc = s_cls.get(n)
            role = sc.primary_role if sc else "sheet"
            fill = "#fff4e5" if (sc and sc.restricted) else "#f5f8fa"
            stroke = "#b96b17" if (sc and sc.restricted) else "#374f5e"
            parts.append(_svg_card(x, y, w_card, h_card, lbl, role, "restricted" if (sc and sc.restricted) else "sheet", fill, stroke))
    parts.append("</svg>")
    return "".join(parts)


def render_to_be_svg(result: Any, advice: SchemaAdvice, lang: str = "en") -> str:
    """Render TO-BE logical/physical proposed ERD SVG with PK/FK/View evidence."""
    tbls = advice.tables[:15]
    if not tbls:
        return ""
    w_card, h_card = 225, 58
    cols = 3
    rows_cnt = max(1, (len(tbls) + cols - 1) // cols)
    width = 760
    height = 50 + rows_cnt * 105
    pos = {t["table_name"]: (22 + (i % cols) * 248, 24 + (i // cols) * 105) for i, t in enumerate(tbls)}

    parts = [
        f'<svg role="img" aria-label="{escape("TO-BE Relational Model ERD")}" viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg">',
        '<defs>'
        '<marker id="erd-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        '<path d="M0 0 L10 5 L0 10Z" fill="#157347"/></marker>'
        '</defs>',
    ]
    for fk in advice.foreign_keys[:24]:
        st, tt = fk["source_table"], fk["target_table"]
        if st in pos and tt in pos:
            x1, y1 = pos[st]
            x2, y2 = pos[tt]
            mx, my = (x1 + x2 + w_card) // 2, (y1 + y2 + h_card) // 2
            parts.append(
                f'<line x1="{x1 + w_card // 2}" y1="{y1 + h_card}" x2="{x2 + w_card // 2}" y2="{y2}" '
                'stroke="#157347" stroke-width="2" marker-end="url(#erd-arrow)"/>'
                f'<text x="{mx}" y="{my - 4}" font-size="9" font-weight="700" fill="#124d2c">{escape(fk["multiplicity"])}</text>'
            )
    for t in tbls:
        x, y = pos[t["table_name"]]
        pk = ",".join(t["primary_key"]) if t["primary_key"] else "no_pk"
        sub = f"{t['semantic_role']} · PK({pk}) · {t['row_count']}r"
        badge = t["verification_state"]
        fill = "#edf7f1" if t["verification_state"] == "verified" else "#f8fbfc"
        stroke = "#157347" if t["verification_state"] == "verified" else "#4f7c8a"
        parts.append(_svg_card(x, y, w_card, h_card, t["table_name"], sub, badge, fill, stroke))
    parts.append("</svg>")
    return "".join(parts)


def render_as_is_mermaid(result: Any, advice: SchemaAdvice) -> str:
    """Generate standalone AS-IS topology Mermaid diagram (flowchart LR)."""
    lines = ["%% ExcelLens AS-IS Workbook Topology (Observed & Inferred Layout)", "flowchart LR"]
    for reg in result.regions:
        if reg.resolved:
            s_lbl = _display_name(result, reg.sheet, reg.sheet).replace('"', "'")
            r_lbl = _display_name(result, reg.alias, reg.alias).replace('"', "'")
            lines.append(f'  {reg.sheet}["{s_lbl}"] --> {reg.alias.replace("/", "_")}["{r_lbl} ({reg.rows} rows · {reg.coverage})"]')
    lin = getattr(result, "lineage", None)
    if lin is not None:
        for edge in lin.region_edges[:30]:
            s = re.sub(r"[^A-Za-z0-9_]", "_", str(edge["source"]))
            t = re.sub(r"[^A-Za-z0-9_]", "_", str(edge["target"]))
            lines.append(f'  {s} -. "{edge["ref_kind"]} ({edge["count"]})" .-> {t}')
    return "\n".join(lines) + "\n"


def render_to_be_mermaid(
    result: Any,
    advice: SchemaAdvice,
    *,
    materialized_tables: set[str] | None = None,
) -> str:
    """Generate standalone TO-BE Relational ERD (erDiagram), separating recommended vs materialized objects."""
    scope_note = "materialized_physical" if materialized_tables is not None else "recommended_logical_proposal"
    lines = [f"%% ExcelLens TO-BE Relational ERD ({scope_note})", "erDiagram"]
    for t in advice.tables:
        tname = re.sub(r"[^A-Za-z0-9_]", "_", t["table_name"])
        lines.append(f"  {tname} {{")
        for c in t["columns"][:16]:
            pk_mark = " PK" if c["is_pk"] else ""
            ctype = re.sub(r"[^A-Za-z0-9_]", "_", c["sql_type"])
            cname = re.sub(r"[^A-Za-z0-9_]", "_", c["sql_name"])
            lines.append(f"    {ctype} {cname}{pk_mark}")
        if materialized_tables is not None:
            mat_flag = "materialized" if t["table_name"] in materialized_tables else "not_materialized"
            lines.append(f"    VARCHAR _status_{mat_flag}")
        lines.append("  }")
    for fk in advice.foreign_keys:
        st = re.sub(r"[^A-Za-z0-9_]", "_", fk["source_table"])
        tt = re.sub(r"[^A-Za-z0-9_]", "_", fk["target_table"])
        rel_sym = "}o--||" if "many" in fk["multiplicity"] else "||--||"
        cols_lbl = ",".join(fk["source_columns"])
        lines.append(f'  {st} {rel_sym} {tt} : "{cols_lbl} ({fk["verification_state"]} | validation_only)"')
    return "\n".join(lines) + "\n"


def render_mermaid_erd(result: Any, advice: SchemaAdvice, *, materialized_tables: set[str] | None = None) -> str:
    """Generate standalone valid Mermaid TO-BE erDiagram (compatibility alias)."""
    return render_to_be_mermaid(result, advice, materialized_tables=materialized_tables)
