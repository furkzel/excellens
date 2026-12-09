"""Static, security-gated OpenXML Workbook Object Inventory for ExcelLens V2."""
from dataclasses import asdict, dataclass, field
from typing import Any

from src.capabilities import CapabilityState
from src.extractor import MAIN, WorkbookReader, integer, local, q, rectangle, relation_id
from src.security import AuditError

REL_TYPES_EXTRA = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "http://purl.oclc.org/ooxml/officeDocument/relationships",
)


@dataclass(frozen=True, slots=True)
class InventoryObject:
    """Single statically inspected or detected-only workbook object."""

    category: str
    object_id: str
    sheet_alias: str | None
    name: str | None
    part_path: str | None
    status: str  # parsed | detected_only | unsupported | restricted | unresolved
    capability_state: CapabilityState
    target_ref: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self, report_policy: str = "redacted") -> dict[str, Any]:
        show_names = report_policy == "internal"
        safe_target = self.target_ref
        if self.status == "restricted":
            safe_target = "restricted"
        elif not show_names and self.category in (
            "named_range",
            "hyperlink",
            "external_workbook",
            "query_table",
            "connection",
            "pivot_table",
            "pivot_cache",
            "pivot_cache_records",
            "macro_button_ref",
        ):
            safe_target = "redacted" if self.target_ref else None
        return {
            "category": self.category,
            "object_id": self.object_id,
            "sheet_alias": self.sheet_alias,
            "name": self.name if show_names else None,
            "part_path": self.part_path if show_names else None,
            "status": self.status,
            "capability_state": self.capability_state.value,
            "target_ref": safe_target,
            "details": dict(self.details),
        }


@dataclass(frozen=True, slots=True)
class PivotSummary:
    """Static pivot definition + cache metadata without opening pivotCacheRecords."""

    pivot_id: str
    sheet_alias: str
    name: str | None
    cache_id: str | None
    location_ref: str | None
    source_sheet_alias: str | None
    source_ref: str | None
    source_table_name: str | None
    status: str
    capability_state: CapabilityState
    shared_cache_group: str | None = None

    def to_dict(self, report_policy: str = "redacted") -> dict[str, Any]:
        show_names = report_policy == "internal"
        return {
            "pivot_id": self.pivot_id,
            "sheet_alias": self.sheet_alias,
            "name": self.name if show_names else None,
            "cache_id": self.cache_id,
            "location_ref": self.location_ref,
            "source_sheet_alias": self.source_sheet_alias,
            "source_ref": self.source_ref if self.status != "restricted" else None,
            "source_table_name": self.source_table_name if show_names else None,
            "status": self.status,
            "capability_state": self.capability_state.value,
            "shared_cache_group": self.shared_cache_group,
        }


@dataclass(slots=True)
class WorkbookInventory:
    """Complete static inventory separating parsed, detected_only, unsupported, restricted, unresolved objects."""

    objects: list[InventoryObject] = field(default_factory=list)
    pivots: list[PivotSummary] = field(default_factory=list)
    shared_caches: dict[str, list[str]] = field(default_factory=dict)
    sheet_object_counts: dict[str, dict[str, int]] = field(default_factory=dict)
    status_counts: dict[str, int] = field(default_factory=dict)
    has_unsupported_lineage_objects: bool = False
    unsupported_lineage_reasons: list[str] = field(default_factory=list)

    def add(self, obj: InventoryObject) -> None:
        self.objects.append(obj)
        self.status_counts[obj.status] = self.status_counts.get(obj.status, 0) + 1
        if obj.sheet_alias:
            counts = self.sheet_object_counts.setdefault(obj.sheet_alias, {})
            counts[obj.category] = counts.get(obj.category, 0) + 1

    def to_dict(self, report_policy: str = "redacted") -> dict[str, Any]:
        return {
            "status_counts": dict(self.status_counts),
            "sheet_object_counts": {k: dict(v) for k, v in self.sheet_object_counts.items()},
            "shared_caches": {k: list(v) for k, v in self.shared_caches.items()},
            "has_unsupported_lineage_objects": self.has_unsupported_lineage_objects,
            "unsupported_lineage_reasons": list(self.unsupported_lineage_reasons),
            "pivots": [p.to_dict(report_policy) for p in self.pivots],
            "objects": [o.to_dict(report_policy) for o in self.objects],
        }


def _parse_pivot_cache_defs(reader: WorkbookReader) -> dict[str, dict[str, Any]]:
    """Inspect workbook <pivotCaches> + pivotCacheDefinition*.xml (NEVER pivotCacheRecords)."""
    if not reader.workbook or not reader.counts.get("pivot_caches"):
        return {}
    caches: dict[str, dict[str, Any]] = {}
    try:
        for _, elem in reader.spreadsheet(reader.workbook, "workbook", retain=("pivotCaches/pivotCache",)):
            cid = elem.get("cacheId")
            rid = relation_id(elem)
            if not cid or not rid:
                continue
            rel = reader.workbook_rels.get(rid)
            if not rel or not rel.target or rel.target not in reader.package.members:
                caches[cid] = {"part": None, "status": "unresolved"}
                continue
            src_info: dict[str, Any] = {
                "part": rel.target,
                "status": "parsed",
                "source_sheet_name": None,
                "source_ref": None,
                "source_name": None,
                "external": False,
                "record_count": integer(elem.get("recordCount")),
            }
            try:
                for path, node in reader.spreadsheet(
                    rel.target,
                    "pivotCacheDefinition",
                    track=("cacheSource", "cacheSource/worksheetSource", "cacheSource/consolidation", "cacheSource/extLst"),
                ):
                    tag_name = local(path[-1])
                    if tag_name == "pivotCacheDefinition":
                        rc = integer(node.get("recordCount"))
                        if rc is not None:
                            src_info["record_count"] = rc
                    elif tag_name == "cacheSource":
                        ctype = node.get("type", "worksheet")
                        src_info["source_type"] = ctype
                        if ctype != "worksheet":
                            src_info["external"] = True
                            src_info["status"] = "detected_only"
                    elif tag_name == "worksheetSource":
                        src_info["source_sheet_name"] = node.get("sheet")
                        src_info["source_ref"] = node.get("ref")
                        src_info["source_name"] = node.get("name")
            except AuditError:
                src_info["status"] = "unresolved"
            caches[cid] = src_info
    except AuditError:
        return caches
    return caches


def _parse_drawing_part(
    reader: WorkbookReader,
    drawing_part: str,
    drawing_rels: dict[str, Any],
) -> dict[str, Any]:
    """Statically summarize drawing shapes, button macro refs, and linked chart parts."""
    stats = {"shapes": 0, "pictures": 0, "charts": [], "macro_refs": [], "controls": 0}
    try:
        data = reader.package.binary(drawing_part)
    except AuditError:
        return stats
    if len(data) > reader.package.limits.optional_bytes:
        return stats
    from xml.etree.ElementTree import ParseError
    from src.security import DefusedXMLParser, DefusedXmlException

    if DefusedXMLParser is None:
        return stats
    parser = DefusedXMLParser(forbid_dtd=True, forbid_entities=True, forbid_external=True)
    try:
        parser.feed(data)
        root_elem = parser.close()
    except (DefusedXmlException, ParseError):
        stats["parse_failed"] = True
        return stats
    if root_elem is None:
        return stats
    for elem in root_elem.iter():
        tag = local(elem.tag)
        if tag in ("sp", "cxnSp"):
            stats["shapes"] += 1
        elif tag == "pic":
            stats["pictures"] += 1
        elif tag == "chart":
            rid = None
            for k, v in elem.attrib.items():
                if local(k) == "id":
                    rid = v
                    break
            rel = drawing_rels.get(rid) if rid else None
            if rel and rel.target:
                stats["charts"].append(rel.target)
        macro_attr = elem.get("macro")
        if macro_attr and len(stats["macro_refs"]) < 64:
            stats["macro_refs"].append(macro_attr[:128])
    return stats


def _parse_chart_title(reader: WorkbookReader, chart_part: str) -> str | None:
    try:
        data = reader.package.binary(chart_part)
    except AuditError:
        return None
    if len(data) > reader.package.limits.optional_bytes:
        return None
    from xml.etree.ElementTree import ParseError
    from src.security import DefusedXMLParser, DefusedXmlException

    if DefusedXMLParser is None:
        return None
    parser = DefusedXMLParser(forbid_dtd=True, forbid_entities=True, forbid_external=True)
    try:
        parser.feed(data)
        root = parser.close()
    except (DefusedXmlException, ParseError):
        return None
    if root is None:
        return None
    for elem in root.iter():
        if local(elem.tag) == "title":
            texts = [t.text.strip() for t in elem.iter() if local(t.tag) == "t" and t.text and t.text.strip()]
            if texts:
                return " ".join(texts)[:160]
    return None


def build_workbook_inventory(
    reader: WorkbookReader,
    scan_outputs: dict[str, Any] | None = None,
    result: Any = None,
) -> WorkbookInventory:
    """Build static workbook object inventory while respecting visibility/protection boundaries."""
    inv = WorkbookInventory()
    sheet_by_name = {s.name.casefold(): s for s in reader.sheets}
    table_lookup: dict[str, tuple[str, str]] = {}

    # 1. Sheets & Chartsheets (including restricted sheets without opening them)
    for sheet in reader.sheets:
        restricted = (
            reader.workbook_protected
            or sheet.protected
            or sheet.visibility != "visible"
            or sheet.kind == "other"
        )
        if sheet.kind == "chartsheet":
            inv.add(InventoryObject(
                category="chartsheet",
                object_id=sheet.alias,
                sheet_alias=sheet.alias,
                name=sheet.name,
                part_path=sheet.part,
                status="restricted" if restricted else "detected_only",
                capability_state=CapabilityState.RESTRICTED if restricted else CapabilityState.UNSUPPORTED,
                details={"visibility": sheet.visibility},
            ))
            continue

        status = "restricted" if restricted else "parsed"
        cap = CapabilityState.RESTRICTED if restricted else CapabilityState.VERIFIED
        inv.add(InventoryObject(
            category="worksheet",
            object_id=sheet.alias,
            sheet_alias=sheet.alias,
            name=sheet.name if not restricted else None,
            part_path=sheet.part if not restricted else None,
            status=status,
            capability_state=cap,
            details={
                "visibility": sheet.visibility,
                "protected": bool(sheet.protected or reader.workbook_protected),
                "hidden_rows": bool(sheet.hidden_rows),
                "hidden_column_spans": len(sheet.hidden_columns),
            },
        ))
        if restricted:
            continue

        # Tables on accessible sheets
        for idx, tbl in enumerate(reader.tables(sheet), 1):
            t_alias = f"{sheet.alias}/T{idx:03}"
            if tbl.name:
                table_lookup[tbl.name.casefold()] = (sheet.alias, t_alias)
            inv.add(InventoryObject(
                category="excel_table",
                object_id=t_alias,
                sheet_alias=sheet.alias,
                name=tbl.name or None,
                part_path=None,
                status="parsed",
                capability_state=CapabilityState.VERIFIED,
                target_ref=f"R{tbl.first_row}C{tbl.first_col}:R{tbl.last_row}C{tbl.last_col}",
                details={"headers": tbl.headers, "totals": tbl.totals, "connection_id": tbl.connection},
            ))

        # Merge/DataValidation/ConditionalFormatting counts from sheet scan output
        out = scan_outputs.get(sheet.alias) if scan_outputs else None
        if out is not None and out.layout:
            for key, cat in (
                ("mergeCell", "merged_range"),
                ("dataValidation", "data_validation"),
                ("conditionalFormatting", "conditional_formatting"),
            ):
                cnt = int(out.layout.get(key, 0))
                if cnt:
                    inv.add(InventoryObject(
                        category=cat,
                        object_id=f"{sheet.alias}/{cat}",
                        sheet_alias=sheet.alias,
                        name=cat,
                        part_path=sheet.part,
                        status="parsed",
                        capability_state=CapabilityState.VERIFIED,
                        details={"count": cnt, "coordinates_count": len(sheet.merges) if key == "mergeCell" else cnt},
                    ))
        elif sheet.merges:
            inv.add(InventoryObject(
                category="merged_range",
                object_id=f"{sheet.alias}/merged_range",
                sheet_alias=sheet.alias,
                name="mergeCell",
                part_path=sheet.part,
                status="parsed",
                capability_state=CapabilityState.VERIFIED,
                details={"count": len(sheet.merges)},
            ))

    # 2. Named Ranges (accessible only)
    restricted_sheet_names = {
        s.name.casefold()
        for s in reader.sheets
        if not reader.accessible(s) and s.name
    }
    for idx, (n_name, scope_idx, target) in enumerate(reader.defined, 1):
        scope_alias = None
        scope_restricted = False
        if scope_idx is not None:
            s_i = integer(scope_idx, 0, len(reader.sheets) - 1)
            if s_i is not None:
                scope_alias = reader.sheets[s_i].alias
                scope_restricted = not reader.accessible(reader.sheets[s_i])
        t_cf = (target or "").casefold()
        if not scope_restricted and restricted_sheet_names:
            scope_restricted = any(sn in t_cf for sn in restricted_sheet_names)
        inv.add(InventoryObject(
            category="named_range",
            object_id=f"N{idx:03}",
            sheet_alias=None if scope_restricted else scope_alias,
            name=None if scope_restricted else n_name,
            part_path=None if scope_restricted else reader.workbook,
            status="restricted" if scope_restricted else "parsed",
            capability_state=CapabilityState.RESTRICTED if scope_restricted else CapabilityState.VERIFIED,
            target_ref="restricted" if scope_restricted else target,
        ))
    if reader.counts.get("defined_names", 0) > len(reader.defined):
        diff = reader.counts["defined_names"] - len(reader.defined)
        inv.add(InventoryObject(
            category="named_range_hidden_or_capped",
            object_id="N_RESTRICTED",
            sheet_alias=None,
            name=None,
            part_path=None,
            status="restricted",
            capability_state=CapabilityState.RESTRICTED,
            details={"count": diff},
        ))

    # 3. Hyperlinks, Drawings, Charts, Buttons/Macros & Pivots per visible sheet
    pivot_caches = _parse_pivot_cache_defs(reader) if not reader.workbook_protected else {}
    has_optional_objs = any(
        reader.counts.get(k, 0) > 0
        for k in ("pivots", "charts", "pivot_caches", "external_workbooks", "query_tables", "connection_parts")
    )
    chart_ord = 0
    link_ord = 0
    pivot_ord = 0

    for sheet in reader.sheets:
        if not reader.accessible(sheet):
            continue
        out = scan_outputs.get(sheet.alias) if scan_outputs else None
        out_layout = out.layout if out is not None else {}
        out_links = getattr(out, "hyperlinks", ()) if out is not None else ()
        out_drawings = getattr(out, "drawings", ()) if out is not None else ()
        out_vml = getattr(out, "legacy_drawings", ()) if out is not None else ()
        need_rels = bool(
            out_links
            or out_drawings
            or out_vml
            or out_layout.get("drawing")
            or out_layout.get("legacyDrawing")
            or out_layout.get("pivotTablePart")
            or reader.counts.get("pivots")
            or reader.counts.get("charts")
            or reader.counts.get("query_tables")
            or any(
                k.startswith("xl/drawings/") or k.startswith("xl/pivotTables/")
                for k in reader.package.members
            )
        )
        if not need_rels and not has_optional_objs:
            continue
        try:
            s_rels = reader.relationships(sheet.part) if sheet.part else {}
        except AuditError:
            s_rels = {}

        # Hyperlinks
        for h_item in out_links[:256]:
            link_ord += 1
            rid = h_item.get("rid")
            rel = s_rels.get(rid) if rid else None
            loc = h_item.get("location")
            tgt = rel.target if (rel and rel.target) else ("external_url" if rid and not rel else loc)
            inv.add(InventoryObject(
                category="hyperlink",
                object_id=f"{sheet.alias}/H{link_ord:03}",
                sheet_alias=sheet.alias,
                name=h_item.get("ref"),
                part_path=sheet.part,
                status="parsed",
                capability_state=CapabilityState.VERIFIED,
                target_ref=str(tgt)[:200] if tgt else None,
                details={"ref": h_item.get("ref"), "has_external_rel": bool(rid)},
            ))

        # Drawings, shapes, macro buttons, charts
        for rel_id, rel in s_rels.items():
            rk = rel.kind.rsplit("/", 1)[-1].casefold()
            if rk == "drawing" and rel.target:
                try:
                    d_rels = reader.relationships(rel.target)
                except AuditError:
                    d_rels = {}
                d_stats = _parse_drawing_part(reader, rel.target, d_rels)
                inv.add(InventoryObject(
                    category="drawing",
                    object_id=f"{sheet.alias}/D_{rel_id}",
                    sheet_alias=sheet.alias,
                    name=f"drawing:{rel_id}",
                    part_path=rel.target,
                    status="unresolved" if d_stats.get("parse_failed") else "parsed",
                    capability_state=CapabilityState.FAILED if d_stats.get("parse_failed") else CapabilityState.VERIFIED,
                    details={
                        "shapes": d_stats["shapes"],
                        "pictures": d_stats["pictures"],
                        "charts": len(d_stats["charts"]),
                        "macro_refs": len(d_stats["macro_refs"]),
                    },
                ))
                for m_ref in d_stats["macro_refs"]:
                    inv.add(InventoryObject(
                        category="macro_button_ref",
                        object_id=f"{sheet.alias}/MB_{len(inv.objects)+1}",
                        sheet_alias=sheet.alias,
                        name=m_ref,
                        part_path=rel.target,
                        status="detected_only",
                        capability_state=CapabilityState.INFERRED,
                        target_ref=m_ref,
                    ))
                for c_part in d_stats["charts"]:
                    chart_ord += 1
                    c_title = _parse_chart_title(reader, c_part)
                    inv.add(InventoryObject(
                        category="chart",
                        object_id=f"{sheet.alias}/CH{chart_ord:03}",
                        sheet_alias=sheet.alias,
                        name=c_title or f"Chart {chart_ord}",
                        part_path=c_part,
                        status="parsed" if c_title is not None else "detected_only",
                        capability_state=CapabilityState.INFERRED if c_title is not None else CapabilityState.UNSUPPORTED,
                    ))
            elif rk in ("vmldrawing", "legacydrawing"):
                inv.add(InventoryObject(
                    category="legacy_drawing_or_control",
                    object_id=f"{sheet.alias}/VML_{rel_id}",
                    sheet_alias=sheet.alias,
                    name=rel_id,
                    part_path=rel.target,
                    status="detected_only",
                    capability_state=CapabilityState.UNSUPPORTED,
                ))
            elif rk == "pivottable" and rel.target and rel.target in reader.package.members:
                pivot_ord += 1
                pid = f"{sheet.alias}/PV{pivot_ord:03}"
                p_name = None
                p_cache_id = None
                p_loc = None
                p_status = "parsed"
                try:
                    raw_pv = reader.package.binary(rel.target)
                    if len(raw_pv) > reader.package.limits.optional_bytes:
                        raise AuditError("size_limit", 2)
                    from xml.etree.ElementTree import ParseError
                    from src.security import DefusedXMLParser, DefusedXmlException
                    if DefusedXMLParser is not None:
                        pv_parser = DefusedXMLParser(forbid_dtd=True, forbid_entities=True, forbid_external=True)
                        pv_parser.feed(raw_pv)
                        pv_root = pv_parser.close()
                        if pv_root is not None:
                            p_name = pv_root.get("name")
                            p_cache_id = pv_root.get("cacheId")
                            for child in pv_root:
                                if local(child.tag) == "location":
                                    p_loc = child.get("ref")
                                    break
                except (AuditError, Exception):
                    p_status = "unresolved"

                cache_info = pivot_caches.get(p_cache_id or "", {})
                src_sheet_name = cache_info.get("source_sheet_name")
                src_name = cache_info.get("source_name")
                src_ref = cache_info.get("source_ref")
                src_sheet_alias = None
                src_table_name = None

                if src_sheet_name:
                    s_obj = sheet_by_name.get(src_sheet_name.casefold())
                    if s_obj is not None:
                        if not reader.accessible(s_obj):
                            p_status = "restricted"
                            src_ref = None
                        else:
                            src_sheet_alias = s_obj.alias
                elif src_name:
                    tbl_hit = table_lookup.get(src_name.casefold())
                    if tbl_hit is not None:
                        src_sheet_alias, src_table_name = tbl_hit
                    else:
                        p_status = "unresolved"
                if cache_info.get("external"):
                    p_status = "detected_only"

                cap = (
                    CapabilityState.RESTRICTED
                    if p_status == "restricted"
                    else CapabilityState.UNSUPPORTED
                    if p_status == "detected_only"
                    else CapabilityState.FAILED
                    if p_status == "unresolved"
                    else CapabilityState.VERIFIED
                )
                group_key = f"cache:{p_cache_id}" if p_cache_id else None
                if group_key:
                    inv.shared_caches.setdefault(group_key, []).append(pid)
                summary = PivotSummary(
                    pivot_id=pid,
                    sheet_alias=sheet.alias,
                    name=p_name,
                    cache_id=p_cache_id,
                    location_ref=p_loc,
                    source_sheet_alias=src_sheet_alias,
                    source_ref=src_ref,
                    source_table_name=src_name or src_table_name,
                    status=p_status,
                    capability_state=cap,
                    shared_cache_group=group_key,
                )
                inv.pivots.append(summary)
                inv.add(InventoryObject(
                    category="pivot_table",
                    object_id=pid,
                    sheet_alias=sheet.alias,
                    name=p_name,
                    part_path=rel.target,
                    status=p_status,
                    capability_state=cap,
                    target_ref=f"{src_sheet_alias}:{src_ref or src_name}" if src_sheet_alias else None,
                    details={"cache_id": p_cache_id, "location": p_loc},
                ))
            elif rk == "querytable" and rel.target and rel.target in reader.package.members:
                qt_name = None
                conn_id = None
                try:
                    for _, elem in reader.spreadsheet(rel.target, "queryTable"):
                        qt_name = elem.get("name")
                        conn_id = elem.get("connectionId")
                        break
                except AuditError:
                    pass
                inv.add(InventoryObject(
                    category="query_table",
                    object_id=f"{sheet.alias}/QT_{rel_id}",
                    sheet_alias=sheet.alias,
                    name=qt_name,
                    part_path=rel.target,
                    status="detected_only",
                    capability_state=CapabilityState.UNSUPPORTED,
                    details={"connection_id": conn_id},
                ))

    # 4. External workbooks, Power Query, Embedded Data Model, VBA (explicit non-complete lineage markers)
    for part_name, p_kind in sorted(reader.parts.items()):
        if p_kind == "external_workbooks":
            inv.add(InventoryObject(
                category="external_workbook",
                object_id=f"EXT_{len(inv.objects)+1}",
                sheet_alias=None,
                name=part_name,
                part_path=part_name,
                status="detected_only",
                capability_state=CapabilityState.UNSUPPORTED,
            ))
            inv.has_unsupported_lineage_objects = True
            if "external_workbooks" not in inv.unsupported_lineage_reasons:
                inv.unsupported_lineage_reasons.append("external_workbooks")
        elif p_kind == "power_query" or (reader.counts.get("power_query") and part_name.endswith("item1.xml")):
            inv.add(InventoryObject(
                category="power_query",
                object_id=f"PQ_{len(inv.objects)+1}",
                sheet_alias=None,
                name="PowerQuery",
                part_path=part_name,
                status="detected_only",
                capability_state=CapabilityState.UNSUPPORTED,
            ))
            inv.has_unsupported_lineage_objects = True
            if "power_query" not in inv.unsupported_lineage_reasons:
                inv.unsupported_lineage_reasons.append("power_query")
        elif p_kind == "data_model":
            inv.add(InventoryObject(
                category="data_model",
                object_id=f"DM_{len(inv.objects)+1}",
                sheet_alias=None,
                name="EmbeddedDataModel",
                part_path=part_name,
                status="detected_only",
                capability_state=CapabilityState.UNSUPPORTED,
            ))
            inv.has_unsupported_lineage_objects = True
            if "data_model" not in inv.unsupported_lineage_reasons:
                inv.unsupported_lineage_reasons.append("data_model")
        elif p_kind == "vba":
            inv.add(InventoryObject(
                category="vba_project",
                object_id="VBA_001",
                sheet_alias=None,
                name="vbaProject",
                part_path=part_name,
                status="detected_only",
                capability_state=CapabilityState.INFERRED,
            ))
            inv.has_unsupported_lineage_objects = True
            if "vba_static_only" not in inv.unsupported_lineage_reasons:
                inv.unsupported_lineage_reasons.append("vba_static_only")

    if reader.counts.get("power_query") and not any(o.category == "power_query" for o in inv.objects):
        inv.add(InventoryObject(
            category="power_query",
            object_id="PQ_001",
            sheet_alias=None,
            name="PowerQuery",
            part_path=None,
            status="detected_only",
            capability_state=CapabilityState.UNSUPPORTED,
            details={"count": reader.counts["power_query"]},
        ))
        inv.has_unsupported_lineage_objects = True
        if "power_query" not in inv.unsupported_lineage_reasons:
            inv.unsupported_lineage_reasons.append("power_query")

    if reader.counts.get("charts") and not any(o.category == "chart" for o in inv.objects):
        inv.add(InventoryObject(
            category="chart",
            object_id="CH_DETECTED",
            sheet_alias=None,
            name="Charts",
            part_path=None,
            status="detected_only",
            capability_state=CapabilityState.UNSUPPORTED,
            details={"count": reader.counts["charts"]},
        ))

    if reader.counts.get("pivot_records"):
        inv.add(InventoryObject(
            category="pivot_cache_records",
            object_id="PV_RECORDS",
            sheet_alias=None,
            name="PivotCacheRecords",
            part_path=None,
            status="restricted",
            capability_state=CapabilityState.RESTRICTED,
            details={"count": reader.counts["pivot_records"], "policy": "cache_records_never_extracted"},
        ))

    if result is not None:
        result.inventory = inv
    return inv
