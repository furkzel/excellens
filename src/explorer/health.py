"""Evidence-backed Architectural Intelligence and transparent Advisory Workbook Health Score."""
from __future__ import annotations

from collections import defaultdict
from typing import Any

from .models import (
    ArchitectureCandidate,
    ArchitectureSummary,
    HealthDimensionScore,
    HealthScoreReport,
    ImprovementRecommendation,
    PackageFootprintItem,
    WorkbookIntelligence,
    WorkbookOverview,
)

METHODOLOGY_VERSION = "1.1.0"

_BASE_WEIGHTS = {
    "structural": 0.25,
    "formula": 0.30,
    "traceability": 0.25,
    "technical_errors": 0.20,
}


def build_architecture_summary(
    overview: WorkbookOverview,
    intelligence: WorkbookIntelligence,
    footprints: list[PackageFootprintItem] | None = None,
) -> ArchitectureSummary:
    """Build evidence-backed architectural role candidates without inferring business meaning from sheet names."""
    candidates: list[ArchitectureCandidate] = []
    gm = intelligence.graph_metrics
    in_deg = gm.in_degree if gm else {}
    out_deg = gm.out_degree if gm else {}

    for sh in overview.sheets:
        if not sh.accessible or not sh.discovered:
            continue
        i_d = in_deg.get(sh.name, 0)
        o_d = out_deg.get(sh.name, 0)
        f_ratio = sh.formula_cells / max(1, sh.populated_cells)

        # Sheet-level / region-level evidence-backed candidates
        for reg in sh.regions:
            if reg.is_manual:
                continue
            ev_cls = "observed" if reg.source == "excel_table" else "inferred"
            if reg.region_kind == "parameter_region" or (o_d > 0 and i_d == 0 and reg.formula_ratio < 0.15):
                candidates.append(
                    ArchitectureCandidate(
                        role_category="parameter",
                        sheet_name=sh.name,
                        region_name=reg.name,
                        cell_range=reg.cell_range,
                        evidence_class=ev_cls,
                        rationale=f"Compact low-formula block ({reg.row_count}r x {reg.col_count}c, {reg.formula_ratio:.0%} formulas) supplying {o_d} sheet(s).",
                    )
                )
            elif reg.region_kind in ("summary_region", "cross_tab_matrix") or (i_d > 0 and o_d == 0 and reg.formula_ratio >= 0.35):
                candidates.append(
                    ArchitectureCandidate(
                        role_category="aggregation" if reg.region_kind == "summary_region" else "output",
                        sheet_name=sh.name,
                        region_name=reg.name,
                        cell_range=reg.cell_range,
                        evidence_class=ev_cls,
                        rationale=f"High formula ratio ({reg.formula_ratio:.0%}) consuming {i_d} upstream sheet(s).",
                    )
                )
            elif reg.formula_ratio >= 0.40 and i_d > 0 and o_d > 0:
                candidates.append(
                    ArchitectureCandidate(
                        role_category="intermediate_calc",
                        sheet_name=sh.name,
                        region_name=reg.name,
                        cell_range=reg.cell_range,
                        evidence_class=ev_cls,
                        rationale=f"Intermediate calculation hub ({i_d} upstream -> {o_d} downstream, {reg.formula_ratio:.0%} formulas).",
                    )
                )
            elif reg.formula_ratio < 0.10 and reg.row_count >= 10:
                candidates.append(
                    ArchitectureCandidate(
                        role_category="source",
                        sheet_name=sh.name,
                        region_name=reg.name,
                        cell_range=reg.cell_range,
                        evidence_class=ev_cls,
                        rationale=f"Tabular data block ({reg.row_count:,} rows, {reg.formula_ratio:.0%} formulas).",
                    )
                )
            elif reg.region_kind == "repeated_block":
                candidates.append(
                    ArchitectureCandidate(
                        role_category="repeated_structure",
                        sheet_name=sh.name,
                        region_name=reg.name,
                        cell_range=reg.cell_range,
                        evidence_class=ev_cls,
                        rationale="Repeated row/column structure detected mechanically.",
                    )
                )

        if sh.distant_region_detected:
            candidates.append(
                ArchitectureCandidate(
                    role_category="maintainability_risk",
                    sheet_name=sh.name,
                    region_name="Sparse layout",
                    cell_range=f"1:{sh.observed_rows}",
                    evidence_class="observed",
                    rationale=f"Populated cells span across gaps >=50 rows up to row {sh.observed_rows:,}.",
                )
            )
        if sh.error_cells > 0 or sh.missing_cache_cells > 0:
            candidates.append(
                ArchitectureCandidate(
                    role_category="maintainability_risk",
                    sheet_name=sh.name,
                    region_name="Sheet formulas",
                    cell_range=sh.declared_dimension or "Inspected",
                    evidence_class="observed",
                    rationale=f"{sh.error_cells} error cell(s), {sh.missing_cache_cells} missing formula cache(s).",
                )
            )

    for rc in intelligence.review_candidates[:20]:
        if rc.candidate_kind == "hardcoded_in_formula_region":
            candidates.append(
                ArchitectureCandidate(
                    role_category="manual_intervention",
                    sheet_name=rc.sheet_name,
                    region_name="Formula column",
                    cell_range=rc.coord,
                    evidence_class="inferred",
                    rationale=rc.detail,
                )
            )

    complex_chains: list[tuple[str, ...]] = []
    if gm and gm.longest_chain_path and len(gm.longest_chain_path) >= 3:
        complex_chains.append(gm.longest_chain_path)

    fp_items = footprints if footprints is not None else intelligence.package_footprints
    cat_agg: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    total_comp = 0
    total_uncomp = 0
    for fp in fp_items:
        agg = cat_agg[fp.category]
        agg[0] += 1
        agg[1] += fp.compressed_bytes
        agg[2] += fp.uncompressed_bytes
        total_comp += fp.compressed_bytes
        total_uncomp += fp.uncompressed_bytes

    fp_rows = tuple(
        (cat, vals[0], vals[1], vals[2])
        for cat, vals in sorted(cat_agg.items(), key=lambda x: -x[1][2])
    )
    storage_note = (
        "OOXML ZIP compressed vs uncompressed part footprints reflect file storage only, "
        "not Excel runtime recalculation speed or memory."
    )

    return ArchitectureSummary(
        candidates=tuple(candidates[:80]),
        complex_chains=tuple(complex_chains),
        footprints_by_category=fp_rows,
        total_compressed_bytes=total_comp,
        total_uncompressed_bytes=total_uncomp,
        storage_note=storage_note,
    )


def _bounded_penalty(rate: float, weight: float, max_penalty: float) -> float:
    return min(max_penalty, max(0.0, rate) * weight)


def compute_health_score(
    overview: WorkbookOverview,
    intelligence: WorkbookIntelligence,
    architecture: ArchitectureSummary | None = None,
) -> HealthScoreReport:
    """Compute a transparent, deterministic, advisory structural health score (0-100)."""
    disclaimer = (
        f"Advisory structural indicator (Methodology v{METHODOLOGY_VERSION}). "
        "Not an industry standard, financial accuracy audit, or business-quality certification."
    )
    acc_sheets = [s for s in overview.sheets if s.accessible and s.discovered]
    total_pop = sum(s.populated_cells for s in acc_sheets)

    if not acc_sheets or total_pop == 0:
        dims = tuple(
            HealthDimensionScore(
                dimension_id=did,
                label_key=f"health_dim_{did}",
                base_weight=w,
                effective_weight=0.0,
                score=None,
                applicable=False,
                status="withheld",
                coverage_note="Insufficient inspected observations.",
            )
            for did, w in _BASE_WEIGHTS.items()
        )
        return HealthScoreReport(
            methodology_version=METHODOLOGY_VERSION,
            overall_score=None,
            status="withheld",
            status_note=(
                "Numeric score withheld: no accessible populated worksheets inspected."
                if not overview.workbook_protected
                else "Numeric score withheld: workbook structure is protected/restricted."
            ),
            disclaimer=disclaimer,
            dimensions=dims,
            recommendations=(),
        )

    any_partial = (
        any(s.accessible and (not s.discovered or s.coverage != "exact") for s in overview.sheets)
        or bool(intelligence.formula_index_truncated)
    )
    any_restricted = overview.restricted_sheets > 0 or overview.workbook_protected
    cov_tag = "Partial / bounded coverage" if (any_partial or any_restricted) else "Full accessible coverage"

    recs: list[ImprovementRecommendation] = []

    # 1. Structural Consistency (25%)
    # Exclude documentation/parameter/free-form sheets from harsh mixed-type penalties
    tabular_sheets = [
        s for s in acc_sheets
        if s.role not in ("documentation", "parameter_table")
        and not (
            s.regions
            and all(r.region_kind in ("parameter_region", "free_form", "sparse_structure") for r in s.regions)
        )
    ]
    total_cols = sum(len(s.columns) for s in tabular_sheets)
    mixed_cols = sum(1 for s in tabular_sheets for c in s.columns if c.detected_type == "mixed")
    dup_hdr_sheets = 0
    bloat_sheets = 0
    for s in acc_sheets:
        hdrs = [c.header.strip().casefold() for c in s.columns if c.header]
        if len(hdrs) != len(set(hdrs)):
            dup_hdr_sheets += 1
        if s.coverage == "exact" and s.declared_rows > max(1000, s.observed_rows * 4) and s.observed_rows > 0:
            bloat_sheets += 1

    mixed_rate = mixed_cols / max(1, total_cols)
    dup_rate = dup_hdr_sheets / max(1, len(acc_sheets))
    complete_sheets = sum(s.coverage == "exact" for s in acc_sheets)
    bloat_rate = bloat_sheets / max(1, complete_sheets)
    s_score = max(
        0.0,
        100.0
        - _bounded_penalty(mixed_rate, 110.0, 45.0)
        - _bounded_penalty(dup_rate, 40.0, 30.0)
        - _bounded_penalty(bloat_rate, 30.0, 25.0),
    )
    s_pos: list[str] = []
    s_neg: list[str] = []
    if mixed_cols == 0:
        if total_cols > 0:
            s_pos.append(f"All {total_cols} profiled tabular columns have consistent dominant types.")
        else:
            s_pos.append("No tabular mixed-type inconsistencies observed (non-tabular/parameter layout preserved).")
    else:
        s_neg.append(f"{mixed_cols}/{total_cols} tabular columns show mixed data types ({mixed_rate:.0%}).")
        for s in tabular_sheets:
            mcols = [c.header for c in s.columns if c.detected_type == "mixed"]
            if mcols:
                recs.append(
                    ImprovementRecommendation(
                        issue=f"{len(mcols)} column(s) contain mixed data types",
                        sheet_name=s.name,
                        location=", ".join(mcols[:3]),
                        evidence=f"Mixed types observed in {s.name}",
                        dimension="Structural Consistency",
                        suggestion="Review text-vs-numeric formatting and placeholder entries in mixed columns.",
                        uncertainty="Based on inspected data rows (excluding header row and parameter/free-form layouts).",
                    )
                )
    if dup_hdr_sheets > 0:
        s_neg.append(f"{dup_hdr_sheets} sheet(s) contain duplicate header labels.")
    if bloat_sheets > 0:
        s_neg.append(f"{bloat_sheets} sheet(s) have declared bounds >4x larger than populated extent.")

    # 2. Formula Consistency (30%)
    fa = intelligence.formula_analytics
    total_f = fa.total_formulas if fa else sum(s.formula_cells for s in acc_sheets)
    f_applicable = total_f > 0
    f_score: float | None = None
    f_pos: list[str] = []
    f_neg: list[str] = []
    if f_applicable:
        inconsistent_cnt = sum(s.inconsistent_formula_count for s in acc_sheets)
        hardcoded_cnt = sum(
            1 for rc in intelligence.review_candidates if rc.candidate_kind == "hardcoded_in_formula_region"
        )
        wide_cnt = sum(
            1 for rc in intelligence.review_candidates if rc.candidate_kind == "wide_range_ref"
        )
        miss_cache = fa.missing_cache_count if fa else sum(s.missing_cache_cells for s in acc_sheets)
        dev_rate = inconsistent_cnt / max(1, total_f)
        hc_rate = hardcoded_cnt / max(1, total_f)
        mc_rate = miss_cache / max(1, total_f)
        wide_rate = wide_cnt / max(1, total_f)
        f_score = max(
            0.0,
            100.0
            - _bounded_penalty(dev_rate, 350.0, 42.0)
            - _bounded_penalty(hc_rate, 300.0, 28.0)
            - _bounded_penalty(mc_rate, 30.0, 8.0)
            - _bounded_penalty(wide_rate, 120.0, 15.0),
        )
        if inconsistent_cnt == 0 and hardcoded_cnt == 0:
            f_pos.append(f"No neighboring formula deviations or hardcoded overrides detected across {total_f:,} formulas.")
        if inconsistent_cnt > 0:
            f_neg.append(f"{inconsistent_cnt} neighboring formula pattern deviation candidate(s).")
        if hardcoded_cnt > 0:
            f_neg.append(f"{hardcoded_cnt} hardcoded value candidate(s) in formula-dominant columns.")
        if miss_cache > 0:
            f_neg.append(
                f"{miss_cache:,}/{total_f:,} formulas lack cached values ({mc_rate:.1%}); "
                "missing cached values reflect uncalculated formulas, not confirmed calculation errors."
            )
        if intelligence.formula_index_truncated:
            f_neg.append("Formula index reached its bounded capacity; formula metrics are partial.")
        for rc in intelligence.review_candidates[:6]:
            if rc.candidate_kind in ("neighbor_deviation", "hardcoded_in_formula_region", "wide_range_ref"):
                recs.append(
                    ImprovementRecommendation(
                        issue=rc.detail,
                        sheet_name=rc.sheet_name,
                        location=rc.coord,
                        evidence=rc.evidence,
                        dimension="Formula Consistency",
                        suggestion="Verify whether this deviation or wide range is intentional.",
                        uncertainty="Heuristic static pattern candidate; not a confirmed calculation error.",
                        coord=rc.coord,
                    )
                )

    # 3. Static Traceability (25%)
    total_refs = (
        (fa.internal_ref_count + fa.cross_sheet_ref_count + fa.external_ref_count + fa.dynamic_unresolved_count)
        if fa else 0
    )
    t_applicable = total_refs > 0 or len(intelligence.edges) > 0
    t_score: float | None = None
    t_pos: list[str] = []
    t_neg: list[str] = []
    if t_applicable:
        gm = intelligence.graph_metrics
        unres_cnt = fa.dynamic_unresolved_count if fa else 0
        ext_cnt = fa.external_ref_count if fa else 0
        scc_cnt = len(gm.scc_groups) if gm else 0
        unres_rate = unres_cnt / max(1, total_refs)
        ext_rate = ext_cnt / max(1, total_refs)
        scc_rate = scc_cnt / max(1, len(acc_sheets))
        t_score = max(
            0.0,
            100.0
            - _bounded_penalty(unres_rate, 160.0, 45.0)
            - _bounded_penalty(ext_rate, 90.0, 30.0)
            - _bounded_penalty(scc_rate, 75.0, 25.0),
        )
        if unres_cnt == 0 and ext_cnt == 0 and scc_cnt == 0:
            t_pos.append(f"All {total_refs:,} observed formula references resolve cleanly inside an acyclic sheet graph.")
        if unres_cnt > 0:
            t_neg.append(f"{unres_cnt:,} dynamic/unresolved/restricted references ({unres_rate:.1%}).")
        if ext_cnt > 0:
            t_neg.append(f"{ext_cnt:,} external workbook references (unverified offline).")
        if scc_cnt > 0:
            t_neg.append(f"{scc_cnt} worksheet-level cyclic group(s) (SCC).")

    # 4. Observed Technical Error Indicators (20%)
    err_cells = sum(s.error_cells for s in acc_sheets)
    err_rate = err_cells / max(1, total_pop)
    e_score = max(0.0, 100.0 - _bounded_penalty(err_rate, 1500.0, 100.0))
    e_pos: list[str] = []
    e_neg: list[str] = []
    if err_cells == 0:
        e_pos.append(f"Zero Excel error cells (#REF!, #DIV/0!, etc.) across {total_pop:,} inspected cells.")
    else:
        e_neg.append(f"{err_cells:,} Excel error cell(s) observed ({err_rate:.2%} of inspected cells).")
        for s in acc_sheets:
            if s.error_cells > 0:
                recs.append(
                    ImprovementRecommendation(
                        issue=f"{s.error_cells} Excel error value(s) detected",
                        sheet_name=s.name,
                        location=s.name,
                        evidence=f"Observed {s.error_cells} error cell(s) in {s.name}",
                        dimension="Technical Error Indicators",
                        suggestion="Inspect flagged error coordinates in Explorer and trace upstream formula inputs.",
                        uncertainty="Confirmed static error cell count within inspected scope.",
                    )
                )

    bases = {
        "structural": f"{total_cols:,} tabular columns  - {len(acc_sheets)} inspected sheets  - {complete_sheets} complete for extent",
        "formula": f"{total_f:,} inspected formulas  - review candidates may be bounded",
        "traceability": f"{total_refs:,} references  - {len(acc_sheets)} inspected sheets",
        "technical_errors": f"{err_cells:,} Excel errors / {total_pop:,} populated cells",
    }
    raw_dims = [
        ("structural", "health_dim_structural", _BASE_WEIGHTS["structural"], s_score, True, s_pos, s_neg),
        ("formula", "health_dim_formula", _BASE_WEIGHTS["formula"], f_score, f_applicable, f_pos, f_neg),
        ("traceability", "health_dim_traceability", _BASE_WEIGHTS["traceability"], t_score, t_applicable, t_pos, t_neg),
        ("technical_errors", "health_dim_technical_errors", _BASE_WEIGHTS["technical_errors"], e_score, True, e_pos, e_neg),
    ]
    applicable_weight_sum = sum(bw for _, _, bw, sc, app, _, _ in raw_dims if app and sc is not None)
    dims_out: list[HealthDimensionScore] = []
    weighted_sum = 0.0
    for did, lkey, bw, sc, app, pos, neg in raw_dims:
        eff_w = (bw / applicable_weight_sum) if (app and sc is not None and applicable_weight_sum > 0) else 0.0
        if app and sc is not None:
            weighted_sum += sc * eff_w
        dims_out.append(
            HealthDimensionScore(
                dimension_id=did,
                label_key=lkey,
                base_weight=bw,
                effective_weight=round(eff_w, 4),
                score=round(sc, 1) if sc is not None else None,
                applicable=app,
                status=("non_applicable" if not app else ("provisional" if (any_partial or any_restricted) else "scored")),
                coverage_note=f"{cov_tag}  - {bases[did]}" if app else "Not applicable (0 applicable observations).",
                positives=tuple(pos),
                negatives=tuple(neg),
            )
        )

    overall = round(max(0.0, min(100.0, weighted_sum)), 1)
    status = "provisional" if (any_partial or any_restricted) else "ready"
    status_note = (
        "Provisional score: some worksheets are partially inspected or restricted; uninspected areas are not assumed error-free."
        if status == "provisional"
        else "Computed across all accessible worksheets within inspected scope."
    )

    status_note += (
        f" {err_cells:,} Excel errors / {total_pop:,} populated cells. "
        f"{sum(d.applicable for d in dims_out)}/4 dimensions weighted over applicable evidence."
    )

    return HealthScoreReport(
        methodology_version=METHODOLOGY_VERSION,
        overall_score=overall,
        status=status,
        status_note=status_note,
        disclaimer=disclaimer,
        dimensions=tuple(dims_out),
        recommendations=tuple(recs[:20]),
    )
