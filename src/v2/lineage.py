"""Formula, range, region, pivot, named-range, structured-reference, and connection lineage."""
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from src.capabilities import CapabilityState
from src.formulas import graph_stats


@dataclass(slots=True)
class LineageRecommendation:
    """Evidence-backed formula/lineage optimization or SQL view migration recommendation."""

    rec_id: str
    category: str
    target_scope: str
    title: str
    evidence: str
    expected_benefit: str
    risk: str
    requires_human_review: bool = True
    safe_to_delete: bool = False
    capability_state: CapabilityState = CapabilityState.INFERRED

    def to_dict(self) -> dict[str, Any]:
        return {
            "rec_id": self.rec_id,
            "category": self.category,
            "target_scope": self.target_scope,
            "title": self.title,
            "evidence": self.evidence,
            "expected_benefit": self.expected_benefit,
            "risk": self.risk,
            "requires_human_review": self.requires_human_review,
            "safe_to_delete": False,
            "capability_state": self.capability_state.value,
        }


@dataclass(slots=True)
class WorkbookLineage:
    """Unified static workbook lineage distinguishing formula flow from relational keys."""

    sheet_nodes: list[str] = field(default_factory=list)
    sheet_edges: list[dict[str, str]] = field(default_factory=list)
    region_edges: list[dict[str, Any]] = field(default_factory=list)
    pivot_source_edges: list[dict[str, Any]] = field(default_factory=list)
    shared_pivot_caches: dict[str, list[str]] = field(default_factory=dict)
    named_edges: list[dict[str, Any]] = field(default_factory=list)
    structured_edges: list[dict[str, Any]] = field(default_factory=list)
    connection_edges: list[dict[str, Any]] = field(default_factory=list)
    cycles: list[tuple[str, ...]] = field(default_factory=list)
    unresolved_summary: dict[str, int] = field(default_factory=dict)
    fully_reconstructable: bool = True
    reconstruction_blockers: list[str] = field(default_factory=list)
    recommendations: list[LineageRecommendation] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "lineage_kind": "static_workbook_lineage_distinct_from_relational_fk",
            "sheet_nodes": list(self.sheet_nodes),
            "sheet_edges": list(self.sheet_edges),
            "region_edges": list(self.region_edges),
            "pivot_source_edges": list(self.pivot_source_edges),
            "shared_pivot_caches": {k: list(v) for k, v in self.shared_pivot_caches.items()},
            "named_edges": list(self.named_edges),
            "structured_edges": list(self.structured_edges),
            "connection_edges": list(self.connection_edges),
            "cycles": [list(c) for c in self.cycles],
            "unresolved_summary": dict(self.unresolved_summary),
            "fully_reconstructable": self.fully_reconstructable,
            "reconstruction_blockers": list(self.reconstruction_blockers),
            "recommendations": [r.to_dict() for r in self.recommendations],
        }


def _find_region_for_coord(regions_by_sheet: dict[str, list], sheet_alias: str, r: int, c: int) -> str:
    for reg in regions_by_sheet.get(sheet_alias, ()):
        if reg.header <= r <= max(reg.last, reg.header) and reg.left <= c <= reg.right:
            return reg.alias
    return f"{sheet_alias}/standalone"


def _find_regions_for_box(
    regions_by_sheet: dict[str, list],
    sheet_alias: str,
    first: tuple[int, int] | None,
    last: tuple[int, int] | None,
) -> list[str]:
    if first is None:
        return [f"{sheet_alias}/full_extent"]
    r1, c1 = first
    r2, c2 = last if last is not None else first
    hits = []
    for reg in regions_by_sheet.get(sheet_alias, ()):
        reg_last = max(reg.last, reg.header)
        if max(r1, reg.header) <= min(r2, reg_last) and max(c1, reg.left) <= min(c2, reg.right):
            hits.append(reg.alias)
    return hits or [f"{sheet_alias}/standalone"]


def build_workbook_lineage(
    result: Any,
    reader: Any,
    formulas: Any,
    inventory: Any = None,
    relational_report: Any = None,
) -> WorkbookLineage:
    """Build region-aware, range-bounded formula, pivot, named-range, structured, and connection lineage."""
    lin = WorkbookLineage()
    lin.sheet_nodes = sorted(formulas.sheet_vertices) if formulas else [s.alias for s in reader.sheets if reader.accessible(s)]
    if formulas:
        _, _, sheet_cycles, _ = graph_stats(formulas.sheet_vertices, formulas.sheet_edges)
        lin.cycles = sorted(sheet_cycles)
        lin.sheet_edges = [
            {"source": s, "target": t, "edge_type": "formula_reference"}
            for s, t in sorted(formulas.sheet_edges)
        ]

    regions_by_sheet: dict[str, list] = {}
    for reg in result.regions:
        regions_by_sheet.setdefault(reg.sheet, []).append(reg)

    # Region-level formula edges from bounded range_edges (never expanding full columns)
    edge_agg: Counter[tuple[str, str, str]] = Counter()
    if formulas:
        for edge in getattr(formulas, "range_edges", ()):
            s_sheet = edge["source_sheet"]
            t_sheet = edge["target_sheet"]
            tr, tc = edge["target_cell"]
            t_scope = _find_region_for_coord(regions_by_sheet, t_sheet, tr, tc)
            if edge["ref_kind"] in ("full_column", "full_row"):
                s_scopes = [f"{s_sheet}/{edge['ref_kind']}"]
            else:
                s_scopes = _find_regions_for_box(regions_by_sheet, s_sheet, edge["first"], edge["last"])
            for s_scope in s_scopes:
                if s_scope != t_scope:
                    edge_agg[(s_scope, t_scope, edge["ref_kind"])] += 1

    for (src_s, tgt_s, rk), cnt in sorted(edge_agg.items()):
        lin.region_edges.append({
            "source": src_s,
            "target": tgt_s,
            "ref_kind": rk,
            "count": cnt,
            "edge_type": "formula_reference",
        })

    if formulas:
        lin.named_edges = list(getattr(formulas, "resolved_named_edges", ()))
        lin.structured_edges = list(getattr(formulas, "resolved_structured_edges", ()))
        lin.unresolved_summary = {k: int(v) for k, v in formulas.unresolved.items() if v}

    # Pivot source lineage + shared cache clusters
    if inventory is not None:
        for pv in getattr(inventory, "pivots", ()):
            src_scope = None
            if pv.source_sheet_alias and pv.source_ref:
                from src.extractor import rectangle
                b = rectangle(pv.source_ref)
                if b:
                    hits = _find_regions_for_box(regions_by_sheet, pv.source_sheet_alias, (b[0], b[1]), (b[2], b[3]))
                    src_scope = hits[0] if hits else pv.source_sheet_alias
            elif pv.source_sheet_alias:
                src_scope = pv.source_sheet_alias
            lin.pivot_source_edges.append({
                "pivot_id": pv.pivot_id,
                "pivot_sheet": pv.sheet_alias,
                "source_scope": src_scope,
                "cache_id": pv.cache_id,
                "status": pv.status,
                "edge_type": "pivot_cache_source",
            })
        lin.shared_pivot_caches = {
            k: list(v) for k, v in getattr(inventory, "shared_caches", {}).items() if len(v) > 1
        }

    # Connection targets
    for conn_id, targets in sorted(getattr(reader, "connection_targets", {}).items()):
        for tgt in targets:
            lin.connection_edges.append({
                "connection_id": f"L{conn_id}",
                "target": tgt,
                "edge_type": "query_connection",
            })

    # Reconstructability gate: never claim full reconstruction if unsupported objects or unresolved scope remain
    blockers: list[str] = []
    if inventory is not None and inventory.has_unsupported_lineage_objects:
        blockers.extend(inventory.unsupported_lineage_reasons)
    if reader.counts.get("query_tables"):
        blockers.append("query_tables")
    if reader.counts.get("connection_parts"):
        blockers.append("external_connections")
    if any(not reader.accessible(s) for s in reader.sheets):
        blockers.append("restricted_or_hidden_sheets")
    if any(s.hidden_rows or s.hidden_columns for s in reader.sheets):
        blockers.append("hidden_rows_or_columns")
    if lin.unresolved_summary:
        for uk in sorted(lin.unresolved_summary):
            if uk in ("dynamic", "external", "three_d", "spill", "restricted_sheet", "unknown_function"):
                blockers.append(f"unresolved_formula:{uk}")
    lin.reconstruction_blockers = sorted(set(blockers))
    lin.fully_reconstructable = len(lin.reconstruction_blockers) == 0

    # Evidence-backed recommendations
    recs: list[LineageRecommendation] = []
    rec_n = 0

    # 1. Volatile formula concentration
    if formulas and formulas.stats.get("volatile_formulas", 0):
        vc = formulas.stats["volatile_formulas"]
        recs.append(LineageRecommendation(
            rec_id=f"LREC-{len(recs)+1:03}",
            category="volatile_formula_concentration",
            target_scope="Workbook",
            title=f"{vc} volatile formula cell(s) detected",
            evidence=f"Static scan found {vc} cell(s) invoking volatile functions (NOW/TODAY/RAND/INDIRECT/OFFSET).",
            expected_benefit="Replacing volatile cells with explicit parameter references improves reproducibility and auditability.",
            risk="medium",
            capability_state=CapabilityState.VERIFIED,
        ))

    # 2. Repeated derived patterns / redundant calculations
    if formulas:
        rep_pats = sum(1 for c in formulas.patterns.values() if c >= 2)
        if rep_pats:
            recs.append(LineageRecommendation(
                rec_id=f"LREC-{len(recs)+1:03}",
                category="redundant_calculations",
                target_scope="Workbook",
                title=f"{rep_pats} repeated formula pattern template(s) across workbook",
                evidence=f"{rep_pats} normalized AST signature(s) appear >=2 times.",
                expected_benefit="Consolidating repeated row/column formulas into declarative SQL views reduces formula maintenance.",
                risk="low",
                capability_state=CapabilityState.INFERRED,
            ))

    # 3. SQL View migration candidates for static formula regions without unresolved/volatile syntax
    for reg in result.regions:
        if reg.resolved and reg.formula_count > 0:
            has_blockers = bool(lin.unresolved_summary.get("dynamic") or lin.unresolved_summary.get("external"))
            recs.append(LineageRecommendation(
                rec_id=f"LREC-{len(recs)+1:03}",
                category="sql_view_migration_candidates",
                target_scope=reg.alias,
                title=f"Candidate SQL view migration for calculated region {reg.alias}",
                evidence=f"Region {reg.alias} contains {reg.formula_count} passive formula cell(s) over {reg.rows} row(s).",
                expected_benefit="Materializing deterministic calculations in SQL views preserves canonical inputs separately from derived metrics.",
                risk="medium" if has_blockers else "low",
                capability_state=CapabilityState.INFERRED,
            ))

    # 4. Shared pivot caches
    for cache_key, pv_list in sorted(lin.shared_pivot_caches.items()):
        recs.append(LineageRecommendation(
            rec_id=f"LREC-{len(recs)+1:03}",
            category="shared_pivot_sources",
            target_scope=", ".join(pv_list),
            title=f"Shared pivot cache ({cache_key}) used by {len(pv_list)} pivot tables",
            evidence=f"Pivots {', '.join(pv_list)} reference the same {cache_key}.",
            expected_benefit="Single shared source table/view can serve both reports without duplicating cache snapshots.",
            risk="low",
            capability_state=CapabilityState.VERIFIED,
        ))

    # 5. Repeated derived / matching schemas across sheets (possible consolidation)
    for op in result.proposals:
        if op["op"] == "append" and len(op["regions"]) == 2:
            recs.append(LineageRecommendation(
                rec_id=f"LREC-{len(recs)+1:03}",
                category="repeated_derived_tables",
                target_scope=" + ".join(op["regions"]),
                title=f"Structurally identical tables {op['regions'][0]} and {op['regions'][1]}",
                evidence="Exact column count, role, and homogeneous type parity detected.",
                expected_benefit="Verify business period/entity grain and consolidate with explicit _source_region provenance.",
                risk="medium",
                capability_state=CapabilityState.INFERRED,
            ))

    # 6. Potentially redundant / draft-like isolated sheets (NEVER auto-delete)
    sheet_cls = getattr(result, "sheet_classifications", {}) or {}
    for s_alias, cls_obj in sorted(sheet_cls.items()):
        if cls_obj.primary_role == "draft_candidate":
            recs.append(LineageRecommendation(
                rec_id=f"LREC-{len(recs)+1:03}",
                category="potentially_redundant_sheets",
                target_scope=s_alias,
                title=f"Isolated draft-like sheet {s_alias} requires human review",
                evidence="No inbound/outbound formula links, pivot caches, or verified FK relationships detected statically.",
                expected_benefit="Confirm manually with workbook owner whether sheet is archival/draft or out-of-band input.",
                risk="high_if_deleted_unverified",
                requires_human_review=True,
                safe_to_delete=False,
                capability_state=CapabilityState.INFERRED,
            ))

    lin.recommendations = recs
    result.lineage = lin
    return lin
