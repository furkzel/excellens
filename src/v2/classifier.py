"""Explainable multi-label sheet and region role classification with explicit heuristic bounds."""
from collections import Counter
from dataclasses import dataclass, field
import re
from typing import Any

from src.capabilities import CapabilityState
from src.intelligence import domain_concept, tokens

SUPPORTED_ROLES: tuple[str, ...] = (
    "navigation",
    "documentation",
    "configuration",
    "parameter_table",
    "raw_data",
    "fact_table",
    "dimension_table",
    "mapping_table",
    "reference_table",
    "calculation",
    "staging",
    "pivot_report",
    "dashboard",
    "draft_candidate",
    "unknown",
)

_NAV_WORDS = frozenset({"home", "index", "toc", "contents", "menu", "navigation", "overview", "giris", "icerik"})
_DOC_WORDS = frozenset({"doc", "docs", "documentation", "notes", "readme", "instructions", "glossary", "metadata", "dictionary", "aciklama", "kilavuz"})
_CFG_WORDS = frozenset({"config", "configuration", "settings", "setup", "ayar", "ayarlar", "controls"})
_PARAM_WORDS = frozenset({"param", "params", "parameter", "parameters", "assumption", "assumptions", "rate", "rates", "threshold", "parametre", "varsayim"})
_STAGE_WORDS = frozenset({"stage", "staging", "import", "load", "extract", "temp", "working", "work", "etl", "gecici"})
_DRAFT_WORDS = frozenset({"draft", "scratch", "test", "copy", "old", "tmp", "backup", "v1", "taslak", "deneme"})
_DASH_WORDS = frozenset({"dashboard", "summary", "executive", "kpi", "scorecard", "ozet", "yonetici"})
_RAW_WORDS = frozenset({"raw", "source", "dump", "export", "transactions", "log", "journal", "ledger", "ham"})


@dataclass(frozen=True, slots=True)
class RoleAssignment:
    """Single explainable heuristic role assignment (never a calibrated probability)."""

    role: str
    heuristic_score: float
    evidence: tuple[str, ...]
    capability_state: CapabilityState = CapabilityState.INFERRED
    is_calibrated_probability: bool = False


@dataclass(frozen=True, slots=True)
class EntityClassification:
    """Multi-label classification result for a sheet or region."""

    entity_id: str
    entity_kind: str  # "sheet" | "region"
    primary_role: str
    roles: tuple[RoleAssignment, ...]
    requires_human_confirmation: bool = True
    safe_to_delete: bool = False
    restricted: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "entity_kind": self.entity_kind,
            "primary_role": self.primary_role,
            "roles": [
                {
                    "role": r.role,
                    "heuristic_score": round(r.heuristic_score, 4),
                    "is_calibrated_probability": r.is_calibrated_probability,
                    "capability_state": r.capability_state.value,
                    "evidence": list(r.evidence),
                }
                for r in self.roles
            ],
            "requires_human_confirmation": self.requires_human_confirmation,
            "safe_to_delete": False,
            "restricted": self.restricted,
        }


def _score_region(
    region: Any,
    sheet: Any,
    sheet_obj_counts: dict[str, int],
    verified_keys: set[str],
    fk_sources: set[str],
    fk_targets: set[str],
    pivot_source_sheets: set[str],
    in_degree: int,
    out_degree: int,
) -> EntityClassification:
    col_roles = Counter(c.role for c in region.columns)
    measure_cnt = col_roles["numeric_measure"] + col_roles["currency_amount"] + col_roles["percentage_rate"]
    id_cnt = col_roles["identifier"]
    dim_cnt = col_roles["dimension"]
    temp_cnt = col_roles["temporal"]
    text_cnt = col_roles["text"]
    total_cells = max(1, region.header_cells + region.body_cells)
    formula_density = region.formula_count / total_cells
    label_words = set()
    for lbl in region.labels:
        label_words.update(tokens(lbl))
    concept_hits = sum(1 for lbl in region.labels if domain_concept(lbl))
    sheet_words = set(tokens(sheet.name)) if sheet is not None else set()
    reg_words = set(tokens(region.name)) if region.name else set()
    combined_words = sheet_words | reg_words

    candidates: dict[str, tuple[float, list[str]]] = {}

    def add_sig(role: str, delta: float, reason: str) -> None:
        score, ev = candidates.get(role, (0.0, []))
        candidates[role] = (min(0.95, score + delta), [*ev, reason])

    # Relational & structural signals (multi-signal, never sheet name alone)
    if region.alias in verified_keys and measure_cnt >= 1 and (region.rows >= 15 or fk_sources or id_cnt >= 1):
        add_sig("fact_table", 0.45, f"unique_key_plus_{measure_cnt}_measures_rows={region.rows}")
    elif measure_cnt >= 1 and (id_cnt >= 1 or temp_cnt >= 1) and formula_density < 0.35:
        add_sig("fact_table", 0.35, f"measures={measure_cnt},identifiers={id_cnt},temporal={temp_cnt}")
    if region.alias in fk_sources:
        add_sig("fact_table", 0.25, "outbound_foreign_key_candidate")
    if temp_cnt >= 1 and concept_hits >= 1:
        add_sig("fact_table", 0.15, f"temporal_and_domain_concepts={concept_hits}")

    if region.alias in fk_targets and measure_cnt == 0:
        add_sig("dimension_table", 0.45, "inbound_foreign_key_target_unique")
    if id_cnt >= 1 and (dim_cnt >= 1 or text_cnt >= 1) and measure_cnt == 0 and region.rows >= 5:
        add_sig("dimension_table", 0.35, f"identifier_and_descriptive_attrs(dims={dim_cnt},text={text_cnt})")
    if region.alias in verified_keys and id_cnt >= 1 and region.rows <= 5000 and measure_cnt == 0:
        add_sig("dimension_table", 0.20, f"unique_primary_key_rows={region.rows}")

    if id_cnt >= 2 and measure_cnt == 0:
        add_sig("mapping_table", 0.55, f"multi_identifier_bridge(ids={id_cnt},measures=0)")

    if region.reason == "parameter_key_value_block" or (region.width == 2 and region.rows <= 50 and label_words & _PARAM_WORDS):
        add_sig("parameter_table", 0.55, f"two_col_parameter_block(rows={region.rows})")
        add_sig("configuration", 0.30, "parameter_key_value_structure")
    elif (id_cnt == 1 or region.width <= 4) and region.rows <= 100 and measure_cnt == 0:
        add_sig("reference_table", 0.40, f"compact_lookup_table(rows={region.rows},width={region.width})")
    if combined_words & _PARAM_WORDS and region.rows <= 150:
        add_sig("parameter_table", 0.25, "parameter_header_or_sheet_context")
    if combined_words & _CFG_WORDS and region.rows <= 150:
        add_sig("configuration", 0.30, "configuration_structure_and_context")

    if region.formula_count > 0:
        add_sig("calculation", min(0.85, 0.35 + formula_density * 0.6), f"formula_count={region.formula_count},density={formula_density:.2f}")
    if region.formula_count == 0 and "wide_monthly_matrix" in region.flags:
        add_sig("raw_data", 0.30, "wide_monthly_matrix_values")
    if region.formula_count == 0 and region.kind == "inferred" and region.rows >= 20 and region.alias not in fk_targets:
        add_sig("raw_data", 0.28, f"unmodeled_value_rows={region.rows}")
    if combined_words & _RAW_WORDS and region.formula_count == 0:
        add_sig("raw_data", 0.20, "raw_source_context_no_formulas")

    if sheet and sheet.alias in pivot_source_sheets and region.formula_count == 0:
        add_sig("raw_data", 0.22, "feeds_pivot_cache")

    if sheet_obj_counts.get("pivot_table", 0) and (in_degree > 0 or sheet_obj_counts.get("chart", 0)):
        add_sig("pivot_report", 0.45, "sheet_contains_pivot_table_object")

    if combined_words & _STAGE_WORDS and (region.formula_count == 0 or out_degree > 0):
        add_sig("staging", 0.30, "staging_context_and_data_flow")

    if combined_words & _DOC_WORDS and measure_cnt == 0 and text_cnt >= 1:
        add_sig("documentation", 0.40, "descriptive_text_columns")

    if combined_words & _DRAFT_WORDS and out_degree == 0 and in_degree == 0 and region.alias not in fk_targets and region.alias not in fk_sources:
        add_sig("draft_candidate", 0.35, "isolated_no_formula_or_fk_links")

    ranked = sorted(
        (
            RoleAssignment(role=r, heuristic_score=sc, evidence=tuple(ev))
            for r, (sc, ev) in candidates.items()
            if sc >= 0.25
        ),
        key=lambda item: (-item.heuristic_score, item.role),
    )
    if not ranked:
        ranked = [RoleAssignment("unknown", 0.0, ("insufficient_structural_or_relational_signals",))]

    return EntityClassification(
        entity_id=region.alias,
        entity_kind="region",
        primary_role=ranked[0].role,
        roles=tuple(ranked[:4]),
        requires_human_confirmation=True,
        safe_to_delete=False,
        restricted=not region.resolved,
    )


def classify_workbook(
    result: Any,
    reader: Any,
    inventory: Any = None,
    formulas: Any = None,
    relational_report: Any = None,
) -> tuple[dict[str, EntityClassification], dict[str, EntityClassification]]:
    """Compute multi-label explainable classifications for all sheets and resolved regions."""
    verified_keys: set[str] = set()
    fk_sources: set[str] = set()
    fk_targets: set[str] = set()
    if relational_report is not None:
        for k in relational_report.get("keys", ()):
            if k.get("verified"):
                verified_keys.add(str(k["region"]))
        for fk in relational_report.get("foreign_keys", ()):
            if fk.get("valid_fk_candidate"):
                fk_sources.add(str(fk["source_region"]))
                fk_targets.add(str(fk["target_region"]))
    for s, t in getattr(result, "joins", ()):
        fk_sources.add(s.rsplit("/", 1)[0])
        fk_targets.add(t.rsplit("/", 1)[0])

    pivot_source_sheets: set[str] = set()
    if inventory is not None:
        for pv in getattr(inventory, "pivots", ()):
            if pv.source_sheet_alias:
                pivot_source_sheets.add(pv.source_sheet_alias)

    in_deg: dict[str, int] = Counter()
    out_deg: dict[str, int] = Counter()
    if formulas is not None:
        for src_s, tgt_s in getattr(formulas, "sheet_edges", ()):
            out_deg[src_s] += 1
            in_deg[tgt_s] += 1

    sheet_map = {s.alias: s for s in reader.sheets}
    obj_counts = getattr(inventory, "sheet_object_counts", {}) if inventory is not None else {}

    region_classes: dict[str, EntityClassification] = {}
    regions_by_sheet: dict[str, list] = {}
    for region in result.regions:
        regions_by_sheet.setdefault(region.sheet, []).append(region)
        if not region.resolved:
            region_classes[region.alias] = EntityClassification(
                entity_id=region.alias,
                entity_kind="region",
                primary_role="unknown",
                roles=(RoleAssignment("unknown", 0.0, ("unresolved_or_restricted_region",), CapabilityState.RESTRICTED if "hidden_intersection" in region.flags else CapabilityState.FAILED),),
                requires_human_confirmation=True,
                safe_to_delete=False,
                restricted="hidden_intersection" in region.flags,
            )
            continue
        sh = sheet_map.get(region.sheet)
        rc = _score_region(
            region,
            sh,
            obj_counts.get(region.sheet, {}),
            verified_keys,
            fk_sources,
            fk_targets,
            pivot_source_sheets,
            in_deg[region.sheet],
            out_deg[region.sheet],
        )
        region_classes[region.alias] = rc

    sheet_classes: dict[str, EntityClassification] = {}
    formula_cells_by_sheet: Counter[str] = Counter()
    if formulas is not None:
        for node in getattr(formulas, "vertices", ()):
            if isinstance(node, tuple) and node:
                formula_cells_by_sheet[node[0]] += 1

    for sheet in reader.sheets:
        if not reader.accessible(sheet):
            sheet_classes[sheet.alias] = EntityClassification(
                entity_id=sheet.alias,
                entity_kind="sheet",
                primary_role="unknown",
                roles=(RoleAssignment("unknown", 0.0, ("restricted_or_protected_sheet",), CapabilityState.RESTRICTED),),
                requires_human_confirmation=True,
                safe_to_delete=False,
                restricted=True,
            )
            continue

        sc_map: dict[str, tuple[float, list[str]]] = {}

        def add_s(role: str, delta: float, reason: str) -> None:
            score, ev = sc_map.get(role, (0.0, []))
            sc_map[role] = (min(0.95, score + delta), [*ev, reason])

        sobj = obj_counts.get(sheet.alias, {})
        s_regs = [r for r in regions_by_sheet.get(sheet.alias, ()) if r.resolved]
        total_rows = sum(r.rows for r in s_regs)
        s_words = set(tokens(sheet.name))
        hyperlinks_n = sobj.get("hyperlink", 0)
        charts_n = sobj.get("chart", 0) + (1 if sheet.kind == "chartsheet" else 0)
        pivots_n = sobj.get("pivot_table", 0)
        drawings_n = sobj.get("drawing", 0) + sobj.get("macro_button_ref", 0)
        f_cnt = formula_cells_by_sheet.get(sheet.alias, 0) + sum(r.formula_count for r in s_regs)

        # Structural evidence from regions on the sheet
        for r in s_regs:
            rc = region_classes.get(r.alias)
            if rc and rc.primary_role != "unknown":
                add_s(rc.primary_role, 0.38, f"contains_region_{r.alias}_{rc.primary_role}")

        if hyperlinks_n >= 2 or (hyperlinks_n >= 1 and not s_regs):
            add_s("navigation", 0.50 + min(0.30, hyperlinks_n * 0.08), f"hyperlinks={hyperlinks_n}")
        if drawings_n >= 1 and total_rows < 20 and s_words & _NAV_WORDS:
            add_s("navigation", 0.30, "navigation_drawings_or_macros")

        if pivots_n >= 1:
            add_s("pivot_report", 0.70, f"pivot_tables={pivots_n}")
        if charts_n >= 1 or (drawings_n >= 2 and (in_deg[sheet.alias] > 0 or pivots_n > 0)):
            add_s("dashboard", 0.50 + (0.20 if in_deg[sheet.alias] > 0 else 0.0), f"charts={charts_n},drawings={drawings_n},incoming_deps={in_deg[sheet.alias]}")
        elif s_words & _DASH_WORDS and (f_cnt > 0 or in_deg[sheet.alias] > 0 or charts_n > 0):
            add_s("dashboard", 0.35, "kpi_summary_and_incoming_dependencies")

        if f_cnt > 0 and (in_deg[sheet.alias] > 0 or not s_regs):
            add_s("calculation", 0.45, f"formulas={f_cnt},in_degree={in_deg[sheet.alias]}")
        elif f_cnt > 0 and s_regs and all(r.formula_count > 0 for r in s_regs):
            add_s("calculation", 0.40, f"all_regions_formula_driven(formulas={f_cnt})")

        if not s_regs and not f_cnt and not pivots_n and not charts_n and not hyperlinks_n:
            if s_words & _DOC_WORDS:
                add_s("documentation", 0.45, "text_without_tables_and_doc_signals")
            elif s_words & _DRAFT_WORDS:
                add_s("draft_candidate", 0.40, "no_tables_formulas_or_outgoing_dependencies")
            else:
                add_s("documentation", 0.25, "non_tabular_text_sheet_candidate")
        elif s_words & _DRAFT_WORDS and out_deg[sheet.alias] == 0 and sheet.alias not in pivot_source_sheets:
            if not any(r.alias in fk_targets or r.alias in fk_sources for r in s_regs):
                add_s("draft_candidate", 0.35, "isolated_from_lineage_pivots_and_fks")

        if s_words & _CFG_WORDS and total_rows <= 120:
            add_s("configuration", 0.28, "small_settings_or_config_layout")
        if s_words & _PARAM_WORDS and total_rows <= 150:
            add_s("parameter_table", 0.25, "compact_parameter_sheet_layout")
        if sheet.alias in pivot_source_sheets and not pivots_n:
            add_s("raw_data", 0.25, "referenced_as_pivot_cache_source")
        if s_words & _STAGE_WORDS and s_regs and out_deg[sheet.alias] > 0:
            add_s("staging", 0.30, "feeds_downstream_sheets")

        ranked_s = sorted(
            (
                RoleAssignment(role=r, heuristic_score=sc, evidence=tuple(ev))
                for r, (sc, ev) in sc_map.items()
                if sc >= 0.25
            ),
            key=lambda item: (-item.heuristic_score, item.role),
        )
        if not ranked_s:
            ranked_s = [RoleAssignment("unknown", 0.0, ("insufficient_multi_signal_evidence",))]
        sheet_classes[sheet.alias] = EntityClassification(
            entity_id=sheet.alias,
            entity_kind="sheet",
            primary_role=ranked_s[0].role,
            roles=tuple(ranked_s[:5]),
            requires_human_confirmation=True,
            safe_to_delete=False,
            restricted=False,
        )

    result.sheet_classifications = sheet_classes
    result.region_classifications = region_classes
    return sheet_classes, region_classes
