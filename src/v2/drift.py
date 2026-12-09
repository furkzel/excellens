"""Schema Drift and Data Distribution Drift comparison across recurring partner periods and contracts."""
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any

from src.capabilities import CapabilityState
from src.v2.partner_contracts import PartnerContract


def build_period_snapshot(
    result: Any,
    quality_report: dict[str, Any],
    *,
    partner_id: str = "",
    reporting_period: str = "",
    source_sha256: str = "",
    contract: PartnerContract | None = None,
    mapping: dict[str, Any] | None = None,
    report_policy: str = "redacted",
) -> dict[str, Any]:
    """Build a privacy-safe canonical snapshot (zero raw row values) for period-to-period drift comparison."""
    show_names = report_policy == "internal"
    rel_rep = getattr(result, "relational_report", None) or {}
    advice = getattr(result, "schema_advice", None)
    advice_tables = {t["source_region"]: t for t in getattr(advice, "tables", ())} if advice else {}
    col_stats = quality_report.get("column_stats", {})
    fin_totals = quality_report.get("financial_totals", {})

    region_maps = (mapping or {}).get("region_mappings", {}) if mapping else {}
    regions_snap: list[dict[str, Any]] = []
    for reg in result.regions:
        if not reg.resolved or not reg.rows:
            continue
        adv_t = advice_tables.get(reg.alias, {})
        rm = region_maps.get(reg.alias) or {}
        canon_by_cid = {
            m.get("source_col_id"): m.get("canonical_name")
            for m in rm.get("columns", ())
            if m.get("canonical_name")
        }
        cols_snap: list[dict[str, Any]] = []
        for idx in range(reg.width):
            cid = f"C{idx + 1:03}"
            c_alias = f"{reg.alias}/{cid}"
            cs = col_stats.get(c_alias, {})
            ft = fin_totals.get(c_alias, {})
            cols_snap.append({
                "col_id": cid,
                "position": idx,
                "name": reg.labels[idx] if (show_names and idx < len(reg.labels)) else cid,
                "canonical_name": canon_by_cid.get(cid),
                "role": cs.get("role", "unknown"),
                "kinds": dict(cs.get("kinds") or {}),
                "missing_rate": cs.get("missing_rate"),
                "uniqueness": cs.get("uniqueness"),
                "mean": cs.get("mean"),
                "iqr": cs.get("iqr"),
                "mad": cs.get("mad"),
                "exact_decimal_sum": ft.get("exact_decimal_sum"),
            })
        dup_val = None
        for m in result.rows.get("Data Profile", ()):
            if m.scope == reg.alias and m.label == "duplicate_candidates" and isinstance(m.value, (int, float)):
                dup_val = float(m.value) / max(1, reg.rows)
        regions_snap.append({
            "region_alias": reg.alias,
            "sheet_alias": reg.sheet,
            "sheet_name": result.aliases.get(reg.sheet, reg.sheet) if show_names else reg.sheet,
            "header_row": reg.header,
            "first_data_row": reg.first,
            "header_height": reg.first - reg.header,
            "row_count": reg.rows,
            "width": reg.width,
            "intended_grain": adv_t.get("intended_grain", reg.role),
            "primary_key": list(adv_t.get("primary_key", [])),
            "duplicate_rate": round(dup_val, 6) if dup_val is not None else None,
            "columns": cols_snap,
        })

    return {
        "schema_version": 1,
        "partner_id": partner_id,
        "reporting_period": reporting_period,
        "source_sha256": source_sha256,
        "contract_id": contract.contract_id if contract else None,
        "contract_version": contract.contract_version if contract else None,
        "currency": contract.currency if contract else None,
        "unit_scale": contract.unit_scale if contract else None,
        "sheet_count": len(getattr(result, "sheet_classifications", {}) or {}),
        "region_count": len(regions_snap),
        "verified_fk_count": len(rel_rep.get("foreign_keys", ())),
        "fd_violation_count": sum(1 for fd in rel_rep.get("functional_dependencies", ()) if not fd.get("holds_exact")),
        "regions": regions_snap,
    }


def _d_diff(a: Any, b: Any) -> str | None:
    if a is None or b is None:
        return None
    try:
        with localcontext() as ctx:
            ctx.prec = 64
            return str(Decimal(str(b)) - Decimal(str(a)))
    except (InvalidOperation, ValueError, TypeError):
        return None


def detect_schema_and_data_drift(
    current_result: Any,
    current_quality: dict[str, Any],
    *,
    partner_id: str = "",
    reporting_period: str = "",
    contract: PartnerContract | None = None,
    mapping: dict[str, Any] | None = None,
    previous_snapshot: dict[str, Any] | None = None,
    report_policy: str = "redacted",
    min_group: int = 10,
) -> dict[str, Any]:
    """Detect schema drift vs contract/previous period AND descriptive distribution drift separately."""
    cur_snap = build_period_snapshot(
        current_result,
        current_quality,
        partner_id=partner_id,
        reporting_period=reporting_period,
        contract=contract,
        mapping=mapping,
        report_policy=report_policy,
    )
    raw_layout_header_drifts: list[dict[str, Any]] = []
    canonical_schema_drifts: list[dict[str, Any]] = []
    schema_drifts: list[dict[str, Any]] = []
    distribution_drifts: list[dict[str, Any]] = []
    comparison_state = "no_baseline"
    temporal_classification = "initial_period"
    not_comparable_reasons: list[str] = []
    region_mappings = (mapping or {}).get("region_mappings", {})

    def _add_schema_drift(rec: dict[str, Any], *, is_raw_layout: bool = False) -> None:
        rec.setdefault("drift_layer", "raw_layout_header" if is_raw_layout else "canonical_schema")
        schema_drifts.append(rec)
        if is_raw_layout:
            raw_layout_header_drifts.append(rec)
        else:
            canonical_schema_drifts.append(rec)

    # 1. Compare against approved PartnerContract
    if contract is not None:
        if contract.currency:
            for issue in current_quality.get("issues", ()):
                if issue["category"] == "currency_and_unit_consistency":
                    schema_drifts.append({
                        "drift_kind": "currency_or_unit_change",
                        "scope": issue["source_coordinates"],
                        "before": f"contract currency={contract.currency}, unit={contract.unit_scale}",
                        "after": str(issue.get("details", {})),
                        "severity": "high",
                        "explanation": "Workbook header/metadata conflicts with approved contract currency or unit scale.",
                    })
        for reg_snap in cur_snap["regions"]:
            r_alias = reg_snap["region_alias"]
            rm = region_mappings.get(r_alias)
            if rm is None:
                continue
            for miss_col in rm.get("missing_required_columns", ()):
                _add_schema_drift({
                    "drift_kind": "removed_or_missing_column",
                    "scope": r_alias,
                    "before": f"required column '{miss_col}' expected by {contract.contract_id} v{contract.contract_version}",
                    "after": "absent_or_unmapped",
                    "severity": "high",
                    "explanation": f"Required contract column '{miss_col}' is missing or could not be matched cleanly.",
                })
            for um in rm.get("unmatched_source_columns", ()):
                _add_schema_drift({
                    "drift_kind": "added_column",
                    "scope": f"{r_alias}/{um}",
                    "before": "not_in_contract",
                    "after": f"unmatched_source_column:{um}",
                    "severity": "medium",
                    "explanation": "Source workbook contains a column absent from the approved contract schema.",
                })
            for cm in rm.get("columns", ()):
                if cm.get("mapping_state") == "ambiguous":
                    _add_schema_drift({
                        "drift_kind": "renamed_or_ambiguous_column",
                        "scope": cm.get("source_alias", r_alias),
                        "before": f"contract_column={cm.get('canonical_name')}",
                        "after": f"ambiguous_conflicts={cm.get('conflicts')}",
                        "severity": "high",
                        "explanation": "Column name/type has concept conflicts requiring explicit owner mapping approval.",
                    })

    # 2. Compare against previous compatible period snapshot
    if previous_snapshot is not None:
        prev_period = previous_snapshot.get("reporting_period", "prior")
        prev_ccy = previous_snapshot.get("currency")
        prev_unit = previous_snapshot.get("unit_scale")
        prev_contract_id = previous_snapshot.get("contract_id")
        if cur_snap["reporting_period"] == prev_period and previous_snapshot.get("reporting_period"):
            temporal_classification = "same_period_revision"
            _add_schema_drift({
                "drift_kind": "unchanged_or_repeated_reporting_period",
                "scope": "workbook",
                "before": prev_period,
                "after": cur_snap["reporting_period"],
                "severity": "medium",
                "explanation": "Same reporting period label as prior baseline snapshot (same_period_revision).",
            }, is_raw_layout=True)
        else:
            temporal_classification = "subsequent_period_drift"

        if prev_ccy and cur_snap.get("currency") and prev_ccy != cur_snap["currency"]:
            not_comparable_reasons.append(f"currency_mismatch:{prev_ccy}!={cur_snap['currency']}")
        if prev_unit and cur_snap.get("unit_scale") and prev_unit != cur_snap["unit_scale"]:
            not_comparable_reasons.append(f"unit_scale_mismatch:{prev_unit}!={cur_snap['unit_scale']}")
        if prev_contract_id and cur_snap.get("contract_id") and prev_contract_id != cur_snap["contract_id"]:
            not_comparable_reasons.append(f"contract_mismatch:{prev_contract_id}!={cur_snap['contract_id']}")

        comparison_state = "not_comparable" if not_comparable_reasons else "compatible"

        if cur_snap["sheet_count"] != previous_snapshot.get("sheet_count") or cur_snap["region_count"] != previous_snapshot.get("region_count"):
            _add_schema_drift({
                "drift_kind": "worksheet_or_region_structure_changed",
                "scope": "workbook",
                "before": f"sheets={previous_snapshot.get('sheet_count')}, regions={previous_snapshot.get('region_count')}",
                "after": f"sheets={cur_snap['sheet_count']}, regions={cur_snap['region_count']}",
                "severity": "medium",
                "explanation": "Workbook sheet or resolved region count changed compared to prior period.",
            }, is_raw_layout=True)
        if cur_snap["fd_violation_count"] != previous_snapshot.get("fd_violation_count"):
            _add_schema_drift({
                "drift_kind": "relationship_or_fd_drift",
                "scope": "workbook",
                "before": f"fd_violations={previous_snapshot.get('fd_violation_count')}",
                "after": f"fd_violations={cur_snap['fd_violation_count']}",
                "severity": "medium",
                "explanation": "Functional dependency violation count changed relative to prior period.",
            })

        prev_regs = previous_snapshot.get("regions", [])
        prev_by_key = {r["region_alias"]: r for r in prev_regs}
        for reg_snap in cur_snap["regions"]:
            pr = prev_by_key.get(reg_snap["region_alias"])
            if pr is None and len(prev_regs) == 1 and len(cur_snap["regions"]) == 1:
                pr = prev_regs[0]
            if pr is None:
                _add_schema_drift({
                    "drift_kind": "new_region_layout",
                    "scope": reg_snap["region_alias"],
                    "before": "absent_in_prior_period",
                    "after": f"rows={reg_snap['row_count']}, cols={reg_snap['width']}",
                    "severity": "medium",
                    "explanation": "Region not matched at same coordinate alias in previous period.",
                }, is_raw_layout=True)
                continue

            if reg_snap["header_row"] != pr["header_row"] or reg_snap["header_height"] != pr["header_height"]:
                _add_schema_drift({
                    "drift_kind": "header_layout_changed",
                    "scope": reg_snap["region_alias"],
                    "before": f"header_row={pr['header_row']}, header_height={pr['header_height']}",
                    "after": f"header_row={reg_snap['header_row']}, header_height={reg_snap['header_height']}",
                    "severity": "medium",
                    "explanation": "Table start row or multi-row header height shifted from prior period.",
                }, is_raw_layout=True)
            if reg_snap["intended_grain"] != pr["intended_grain"]:
                _add_schema_drift({
                    "drift_kind": "inferred_grain_change_pending_review",
                    "scope": reg_snap["region_alias"],
                    "before": pr["intended_grain"],
                    "after": reg_snap["intended_grain"],
                    "severity": "medium",
                    "is_verified_business_change": False,
                    "requires_owner_review": True,
                    "explanation": "Heuristic region grain shifted; requires business owner review before treating as verified change.",
                })
            if pr.get("primary_key") and not reg_snap.get("primary_key"):
                _add_schema_drift({
                    "drift_kind": "key_uniqueness_changed",
                    "scope": reg_snap["region_alias"],
                    "before": f"pk={pr['primary_key']}",
                    "after": "no_unique_single_pk",
                    "severity": "high",
                    "explanation": "Previously unique key column lost uniqueness in the new period.",
                })

            prev_col_names = [c["name"] for c in pr["columns"]]
            cur_col_names = [c["name"] for c in reg_snap["columns"]]
            if prev_col_names != cur_col_names:
                if sorted(prev_col_names) == sorted(cur_col_names):
                    _add_schema_drift({
                        "drift_kind": "column_order_changed",
                        "scope": reg_snap["region_alias"],
                        "before": prev_col_names,
                        "after": cur_col_names,
                        "severity": "medium",
                        "explanation": "Same columns appear in a different horizontal order (raw layout drift).",
                    }, is_raw_layout=True)
                else:
                    # Compare mapped canonical concepts to distinguish header rename vs canonical schema change
                    prev_canon = sorted(c["canonical_name"] for c in pr["columns"] if c.get("canonical_name"))
                    cur_canon = sorted(c["canonical_name"] for c in reg_snap["columns"] if c.get("canonical_name"))
                    is_header_only = bool(prev_canon and prev_canon == cur_canon)
                    _add_schema_drift({
                        "drift_kind": "header_renamed_canonical_preserved" if is_header_only else "columns_added_removed_or_renamed",
                        "scope": reg_snap["region_alias"],
                        "before": prev_col_names,
                        "after": cur_col_names,
                        "canonical_concepts_before": prev_canon,
                        "canonical_concepts_after": cur_canon,
                        "severity": "low" if is_header_only else "medium",
                        "explanation": (
                            "Raw source column headers changed while mapped canonical business concepts remained identical."
                            if is_header_only
                            else "Column set changed relative to previous period."
                        ),
                    }, is_raw_layout=is_header_only)

            # Match columns semantically by canonical_name first, falling back to raw header name
            prev_by_canon = {c["canonical_name"]: c for c in pr["columns"] if c.get("canonical_name")}
            prev_cols_map = {c["name"]: c for c in pr["columns"]}
            for cc in reg_snap["columns"]:
                pc = prev_by_canon.get(cc.get("canonical_name")) if cc.get("canonical_name") else None
                if pc is None:
                    pc = prev_cols_map.get(cc["name"])
                if pc is None:
                    continue
                if set(cc["kinds"].keys()) != set(pc["kinds"].keys()):
                    _add_schema_drift({
                        "drift_kind": "column_data_type_changed",
                        "scope": f"{reg_snap['region_alias']}/{cc.get('canonical_name') or cc['col_id']}",
                        "before": sorted(pc["kinds"].keys()),
                        "after": sorted(cc["kinds"].keys()),
                        "severity": "medium",
                        "explanation": "Observed data type distribution shifted across periods.",
                    })
                if comparison_state == "not_comparable":
                    continue
                # Distribution drift: missing rate delta & financial total delta (flagged as review, NOT error)
                if cc["missing_rate"] is not None and pc["missing_rate"] is not None:
                    mdelta = round(abs(cc["missing_rate"] - pc["missing_rate"]), 6)
                    if mdelta >= 0.05:
                        distribution_drifts.append({
                            "metric": "missing_rate_shift",
                            "scope": f"{reg_snap['region_alias']}/{cc.get('canonical_name') or cc['col_id']}",
                            "comparison_state": comparison_state,
                            "before": pc["missing_rate"],
                            "after": cc["missing_rate"],
                            "delta": round(cc["missing_rate"] - pc["missing_rate"], 6),
                            "is_confirmed_error": False,
                            "requires_business_review": True,
                        })
                fin_delta = _d_diff(pc.get("exact_decimal_sum"), cc.get("exact_decimal_sum"))
                if fin_delta is not None and Decimal(fin_delta) != 0:
                    distribution_drifts.append({
                        "metric": "financial_total_shift",
                        "scope": f"{reg_snap['region_alias']}/{cc.get('canonical_name') or cc['col_id']}",
                        "comparison_state": comparison_state,
                        "before": pc.get("exact_decimal_sum"),
                        "after": cc.get("exact_decimal_sum"),
                        "delta": fin_delta,
                        "is_confirmed_error": False,
                        "requires_business_review": True,
                    })
                if (
                    reg_snap["row_count"] >= min_group
                    and pr["row_count"] >= min_group
                    and cc.get("mean") is not None
                    and pc.get("mean") is not None
                ):
                    distribution_drifts.append({
                        "metric": "descriptive_numeric_shift",
                        "scope": f"{reg_snap['region_alias']}/{cc.get('canonical_name') or cc['col_id']}",
                        "comparison_state": comparison_state,
                        "before": {"mean": pc.get("mean"), "iqr": pc.get("iqr"), "mad": pc.get("mad")},
                        "after": {"mean": cc.get("mean"), "iqr": cc.get("iqr"), "mad": cc.get("mad")},
                        "is_confirmed_error": False,
                        "requires_business_review": True,
                    })

            if comparison_state == "compatible" and pr["row_count"] != reg_snap["row_count"]:
                pct = ((reg_snap["row_count"] - pr["row_count"]) / max(1, pr["row_count"]))
                distribution_drifts.append({
                    "metric": "row_count_shift",
                    "scope": reg_snap["region_alias"],
                    "comparison_state": comparison_state,
                    "before": pr["row_count"],
                    "after": reg_snap["row_count"],
                    "delta": reg_snap["row_count"] - pr["row_count"],
                    "pct_change": round(pct, 4),
                    "is_confirmed_error": False,
                    "requires_business_review": True,
                })
            if comparison_state == "compatible" and reg_snap["duplicate_rate"] is not None and pr.get("duplicate_rate") is not None:
                dr_delta = round(reg_snap["duplicate_rate"] - pr["duplicate_rate"], 6)
                if abs(dr_delta) >= 0.02:
                    distribution_drifts.append({
                        "metric": "duplicate_rate_shift",
                        "scope": reg_snap["region_alias"],
                        "comparison_state": comparison_state,
                        "before": pr["duplicate_rate"],
                        "after": reg_snap["duplicate_rate"],
                        "delta": dr_delta,
                        "is_confirmed_error": False,
                        "requires_business_review": True,
                    })

    return {
        "schema_version": 2,
        "contract_auto_modified": False,
        "comparison_state": comparison_state,
        "temporal_classification": temporal_classification,
        "not_comparable_reasons": not_comparable_reasons,
        "schema_drift_count": len(schema_drifts),
        "raw_layout_header_drift_count": len(raw_layout_header_drifts),
        "canonical_schema_drift_count": len(canonical_schema_drifts),
        "distribution_drift_count": len(distribution_drifts),
        "schema_drift": schema_drifts,
        "raw_layout_header_drift": raw_layout_header_drifts,
        "canonical_schema_drift": canonical_schema_drifts,
        "data_distribution_drift": distribution_drifts,
        "current_snapshot": cur_snap,
    }
