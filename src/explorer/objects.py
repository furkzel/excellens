"""Safe static Pivot Intelligence, Universal OOXML Object Inventory, and Package Footprints."""
from __future__ import annotations

from collections import defaultdict
import re
from typing import Any

from src.extractor import integer, local, relation_id
from src.security import AuditError, DefusedXMLParser, DefusedXmlException
from src.vba_reader import extract_vba_modules

from .models import (
    PackageFootprintItem,
    PivotDetail,
    WorkbookObjectItem,
)
from .session import WorkbookSession

_CHART_SERIES_TAGS = frozenset({
    "barChart", "bar3DChart", "lineChart", "line3DChart", "pieChart", "pie3DChart",
    "doughnutChart", "areaChart", "area3DChart", "scatterChart", "bubbleChart",
    "radarChart", "stockChart", "surfaceChart", "surface3DChart",
})


def _parse_xml_bytes(raw: bytes, max_bytes: int) -> Any | None:
    if DefusedXMLParser is None or len(raw) > max_bytes:
        return None
    parser = DefusedXMLParser(forbid_dtd=True, forbid_entities=True, forbid_external=True)
    try:
        parser.feed(raw)
        return parser.close()
    except (DefusedXmlException, Exception):
        return None


def _footprint_category(part_path: str, part_kind: str) -> str:
    cf = part_path.casefold()
    if part_kind == "worksheets" or cf.startswith("xl/worksheets/"):
        return "worksheets"
    if part_kind == "shared_strings" or "sharedstrings" in cf:
        return "shared_strings"
    if part_kind == "styles" or cf.endswith("/styles.xml"):
        return "styles"
    if part_kind == "calculation_chain" or "calcchain" in cf:
        return "calc_chain"
    if part_kind in ("pivots", "pivot_caches", "pivot_records") or "pivot" in cf:
        return "pivots"
    if part_kind == "charts" or cf.startswith(("xl/charts/", "xl/drawings/")):
        return "charts_drawings"
    if cf.startswith("xl/media/"):
        return "media"
    if part_kind == "vba" or cf.endswith("vbaproject.bin"):
        return "vba"
    if part_kind in ("power_query", "data_model") or cf.startswith("customxml/"):
        return "power_query_model"
    return "other"


def extract_package_footprints(session: WorkbookSession) -> list[PackageFootprintItem]:
    """Read compressed and uncompressed OOXML member footprints from the open ZIP directory."""
    if session.package is None or session.reader is None:
        return []
    footprints: list[PackageFootprintItem] = []
    for part_path, info in sorted(session.package.members.items()):
        p_kind = session.reader.parts.get(part_path, "other")
        footprints.append(
            PackageFootprintItem(
                part_path=part_path,
                category=_footprint_category(part_path, p_kind),
                compressed_bytes=int(getattr(info, "compress_size", 0)),
                uncompressed_bytes=int(getattr(info, "file_size", 0)),
            )
        )
    return footprints


def _parse_pivot_cache_definitions(session: WorkbookSession) -> dict[str, dict[str, Any]]:
    """Inspect pivotCacheDefinition*.xml safely (NEVER reads pivotCacheRecords*.xml)."""
    reader = session.reader
    package = session.package
    if reader is None or package is None or not reader.workbook or reader.workbook_protected:
        return {}
    if not reader.counts.get("pivot_caches"):
        return {}

    caches: dict[str, dict[str, Any]] = {}
    try:
        for _, elem in reader.spreadsheet(reader.workbook, "workbook", retain=("pivotCaches/pivotCache",)):
            cid = elem.get("cacheId")
            rid = relation_id(elem)
            if not cid or not rid:
                continue
            rel = reader.workbook_rels.get(rid)
            if not rel or not rel.target or rel.target not in package.members:
                caches[cid] = {"status": "unresolved", "fields": [], "groupings": [], "calc_fields": []}
                continue
            try:
                raw = package.binary(rel.target)
            except AuditError:
                caches[cid] = {"status": "unresolved", "fields": [], "groupings": [], "calc_fields": []}
                continue
            root = _parse_xml_bytes(raw, package.limits.optional_bytes)
            if root is None:
                caches[cid] = {"status": "unresolved", "fields": [], "groupings": [], "calc_fields": []}
                continue

            info: dict[str, Any] = {
                "part": rel.target,
                "status": "parsed",
                "source_type": "worksheet",
                "source_sheet_name": None,
                "source_ref": None,
                "source_name": None,
                "external": False,
                "refresh_on_load": root.get("refreshOnLoad") in ("1", "true"),
                "refreshed_by": (root.get("refreshedBy") or "")[:64],
                "refreshed_date": (root.get("refreshedDate") or "")[:32],
                "record_count": integer(root.get("recordCount")),
                "save_data": root.get("saveData", "1") not in ("0", "false"),
                "fields": [],
                "groupings": [],
                "calc_fields": [],
            }
            for child in root:
                tag = local(child.tag)
                if tag == "cacheSource":
                    ctype = child.get("type", "worksheet")
                    info["source_type"] = ctype
                    if ctype != "worksheet":
                        info["external"] = True
                        info["status"] = "detected_only"
                    for sub in child:
                        stag = local(sub.tag)
                        if stag == "worksheetSource":
                            info["source_sheet_name"] = sub.get("sheet")
                            info["source_ref"] = sub.get("ref")
                            info["source_name"] = sub.get("name")
                elif tag == "cacheFields":
                    for cf in child:
                        if local(cf.tag) != "cacheField":
                            continue
                        fname = (cf.get("name") or f"Field_{len(info['fields']) + 1}")[:120]
                        info["fields"].append(fname)
                        formula = cf.get("formula")
                        if formula:
                            info["calc_fields"].append((fname, formula[:240]))
                        for sub in cf:
                            if local(sub.tag) == "fieldGroup":
                                grp_by = ""
                                for gsub in sub:
                                    if local(gsub.tag) == "rangePr":
                                        grp_by = gsub.get("groupBy", "range")
                                        break
                                info["groupings"].append(f"{fname} ({grp_by or 'grouped'})")
            caches[cid] = info
    except AuditError:
        return caches
    return caches


def _resolve_pivot_field_name(cache_fields: list[str], fld_idx: int | None, fallback: str) -> str:
    if fld_idx is not None and 0 <= fld_idx < len(cache_fields):
        return cache_fields[fld_idx]
    if fld_idx == -2:
        return "Values"
    return fallback


def _extract_chart_metadata(reader, package, chart_part: str) -> tuple[str | None, str, tuple[str, ...]]:
    """Extract chart title, chart type, and static series formula refs (<c:f>) from chart*.xml."""
    try:
        raw = package.binary(chart_part)
    except AuditError:
        return None, "chart", ()
    root = _parse_xml_bytes(raw, package.limits.optional_bytes)
    if root is None:
        return None, "chart", ()

    title: str | None = None
    chart_type = "chart"
    series_refs: list[str] = []

    for elem in root.iter():
        tag = local(elem.tag)
        if tag == "title" and title is None:
            texts = [t.text.strip() for t in elem.iter() if local(t.tag) == "t" and t.text and t.text.strip()]
            if texts:
                title = " ".join(texts)[:140]
        elif tag in _CHART_SERIES_TAGS and chart_type == "chart":
            chart_type = tag
        elif tag == "f" and elem.text and elem.text.strip():
            ref_txt = elem.text.strip()[:160]
            if ref_txt not in series_refs and len(series_refs) < 24:
                series_refs.append(ref_txt)

    return title, chart_type, tuple(series_refs)


def _extract_comments_for_sheet(reader, package, sheet_rels: dict[str, Any]) -> tuple[int, list[str]]:
    """Extract comment count and sample cell coords on an accessible sheet only."""
    count = 0
    coords: list[str] = []
    for rel in sheet_rels.values():
        rk = rel.kind.rsplit("/", 1)[-1].casefold()
        if rk not in ("comments", "threadedcomment") or not rel.target or rel.target not in package.members:
            continue
        try:
            raw = package.binary(rel.target)
        except AuditError:
            continue
        root = _parse_xml_bytes(raw, package.limits.optional_bytes)
        if root is None:
            continue
        for elem in root.iter():
            tag = local(elem.tag)
            if tag in ("comment", "threadedComment"):
                count += 1
                ref = elem.get("ref")
                if ref and len(coords) < 12:
                    coords.append(ref)
    return count, coords


def extract_universal_objects(
    session: WorkbookSession,
) -> tuple[list[WorkbookObjectItem], list[PivotDetail], list[PackageFootprintItem]]:
    """Safely extract static Pivot Intelligence, Universal OOXML Objects, and Package Footprints."""
    overview = session.overview
    reader = session.reader
    package = session.package
    if overview is None or reader is None or package is None:
        return [], [], []

    footprints = extract_package_footprints(session)
    objects: list[WorkbookObjectItem] = []
    pivots: list[PivotDetail] = []

    sheet_by_name = {s.name.casefold(): s for s in overview.sheets}
    table_lookup: dict[str, tuple[str, str]] = {}

    # 1. Excel Tables & Named Ranges
    for sh in overview.sheets:
        if not sh.accessible:
            continue
        for reg in sh.regions:
            if reg.source == "excel_table":
                table_lookup[reg.name.casefold()] = (sh.name, reg.cell_range)
                objects.append(
                    WorkbookObjectItem(
                        object_id=reg.region_id,
                        category="excel_table",
                        name=reg.name,
                        sheet_name=sh.name,
                        location_ref=reg.cell_range,
                        status="parsed",
                        evidence_class="observed",
                        detail=f"{reg.row_count:,} data rows x {reg.col_count} cols",
                        metadata={"headers": list(reg.headers[:24])},
                    )
                )

    for idx, nr in enumerate(overview.named_ranges, start=1):
        target_cf = nr.target.casefold()
        restricted_target = any(
            not s.accessible and s.name.casefold() in target_cf
            for s in overview.sheets
        )
        objects.append(
            WorkbookObjectItem(
                object_id=f"NR_{idx:03d}",
                category="named_range",
                name=nr.name,
                sheet_name=nr.scope,
                location_ref="Restricted scope" if restricted_target else nr.target,
                status="restricted" if restricted_target else "parsed",
                evidence_class="unavailable" if restricted_target else "observed",
                detail=f"Scope: {nr.scope}",
                upstream_refs=() if restricted_target else (nr.target,),
            )
        )

    # 2. Pivot Cache Definitions & Pivot Tables
    caches = _parse_pivot_cache_definitions(session)
    cache_to_pivots: dict[str, list[str]] = defaultdict(list)
    raw_pivots: list[dict[str, Any]] = []

    pivot_ord = 0
    for sh in overview.sheets:
        if not sh.accessible or not sh.part:
            continue
        r_sh = reader.sheets[sh.index]
        try:
            s_rels = reader.relationships(sh.part)
        except AuditError:
            s_rels = {}

        # Conditional Formatting & Data Validation static summary from worksheet XML (header/footer tags)
        try:
            cf_refs: list[str] = []
            dv_items: list[str] = []
            for _, el in reader.sheet_rules.get(sh.part, ()):
                tname = local(el.tag)
                if tname == "conditionalFormatting":
                    sq = el.get("sqref")
                    if sq and len(cf_refs) < 32:
                        cf_refs.append(sq[:64])
                elif tname == "dataValidation":
                    sq = el.get("sqref") or ""
                    dv_type = el.get("type") or "any"
                    if sq and len(dv_items) < 32:
                        dv_items.append(f"{sq[:40]} ({dv_type})")
            if cf_refs:
                objects.append(
                    WorkbookObjectItem(
                        object_id=f"{sh.alias}_CF",
                        category="conditional_formatting",
                        name=f"Conditional Formatting ({len(cf_refs)})",
                        sheet_name=sh.name,
                        location_ref=", ".join(cf_refs[:4]) + ("…" if len(cf_refs) > 4 else ""),
                        status="parsed",
                        evidence_class="observed",
                        detail=f"{len(cf_refs)} rule range(s)",
                        metadata={"ranges": cf_refs},
                    )
                )
            if dv_items:
                objects.append(
                    WorkbookObjectItem(
                        object_id=f"{sh.alias}_DV",
                        category="data_validation",
                        name=f"Data Validation ({len(dv_items)})",
                        sheet_name=sh.name,
                        location_ref=", ".join(dv_items[:3]) + ("…" if len(dv_items) > 3 else ""),
                        status="parsed",
                        evidence_class="observed",
                        detail=f"{len(dv_items)} validation rule(s)",
                        metadata={"rules": dv_items},
                    )
                )
        except AuditError:
            pass

        # Comments & Threaded Comments (accessible sheet only)
        cmt_cnt, cmt_coords = _extract_comments_for_sheet(reader, package, s_rels)
        if cmt_cnt:
            objects.append(
                WorkbookObjectItem(
                    object_id=f"{sh.alias}_CMT",
                    category="comment",
                    name=f"Comments / Notes ({cmt_cnt})",
                    sheet_name=sh.name,
                    location_ref=", ".join(cmt_coords[:5]) + ("…" if cmt_cnt > 5 else ""),
                    status="parsed",
                    evidence_class="observed",
                    detail=f"{cmt_cnt} comment/note entries on accessible cells",
                )
            )

        # Drawings, Charts, Macro Buttons, Pivot Tables, Query Tables
        for rel_id, rel in s_rels.items():
            rk = rel.kind.rsplit("/", 1)[-1].casefold()
            if rk == "drawing" and rel.target and rel.target in package.members:
                try:
                    d_rels = reader.relationships(rel.target)
                except AuditError:
                    d_rels = {}
                from src.v2.inventory import _parse_drawing_part

                d_stats = _parse_drawing_part(reader, rel.target, d_rels)
                objects.append(
                    WorkbookObjectItem(
                        object_id=f"{sh.alias}_DRW_{rel_id}",
                        category="drawing",
                        name=f"Drawing ({d_stats['shapes']} shapes, {d_stats['pictures']} pics)",
                        sheet_name=sh.name,
                        location_ref=rel.target,
                        status="unresolved" if d_stats.get("parse_failed") else "parsed",
                        evidence_class="observed",
                        detail=f"Shapes: {d_stats['shapes']}, Pictures: {d_stats['pictures']}, Charts: {len(d_stats['charts'])}",
                        metadata=d_stats,
                    )
                )
                for m_ref in d_stats.get("macro_refs", ()):
                    objects.append(
                        WorkbookObjectItem(
                            object_id=f"{sh.alias}_MB_{len(objects) + 1}",
                            category="drawing",
                            name=f"Macro control: {m_ref}",
                            sheet_name=sh.name,
                            location_ref=rel.target,
                            status="detected_only",
                            evidence_class="observed",
                            detail="Static button/control macro assignment (never executed)",
                        )
                    )
                for ch_idx, ch_part in enumerate(d_stats.get("charts", ()), start=1):
                    c_title, c_type, series_refs = _extract_chart_metadata(reader, package, ch_part)
                    up_sheets: list[str] = []
                    for s_ref in series_refs:
                        if "!" in s_ref:
                            s_part = s_ref.split("!", 1)[0].strip("'")
                            s_hit = sheet_by_name.get(s_part.casefold())
                            if s_hit is not None:
                                if not s_hit.accessible:
                                    up_sheets.append(f"{s_hit.alias} (Restricted)")
                                elif s_hit.name not in up_sheets:
                                    up_sheets.append(s_hit.name)
                    objects.append(
                        WorkbookObjectItem(
                            object_id=f"{sh.alias}_CH_{rel_id}_{ch_idx}",
                            category="chart",
                            name=c_title or f"Chart ({c_type})",
                            sheet_name=sh.name,
                            location_ref=ch_part,
                            status="parsed" if (c_title or series_refs) else "detected_only",
                            evidence_class="observed",
                            detail=f"Type: {c_type} · {len(series_refs)} series reference(s)",
                            upstream_refs=series_refs,
                            metadata={"chart_type": c_type, "upstream_sheets": up_sheets},
                        )
                    )
            elif rk == "pivottable" and rel.target and rel.target in package.members:
                pivot_ord += 1
                pid = f"{sh.alias}_PV{pivot_ord:03d}"
                pv_name = f"PivotTable {pivot_ord}"
                cache_id = ""
                loc_ref = ""
                row_fields: list[str] = []
                col_fields: list[str] = []
                filter_fields: list[str] = []
                value_fields: list[tuple[str, str]] = []
                pv_status = "parsed"
                status_note = ""

                try:
                    raw_pv = package.binary(rel.target)
                    pv_root = _parse_xml_bytes(raw_pv, package.limits.optional_bytes)
                except AuditError:
                    pv_root = None

                if pv_root is None:
                    pv_status = "unresolved"
                    status_note = "Could not statically parse pivotTable XML."
                else:
                    pv_name = (pv_root.get("name") or pv_name)[:120]
                    cache_id = pv_root.get("cacheId") or ""
                    cache_info = caches.get(cache_id, {})
                    c_fields = list(cache_info.get("fields", ()))

                    for child in pv_root:
                        tag = local(child.tag)
                        if tag == "location":
                            loc_ref = child.get("ref") or ""
                        elif tag == "rowFields":
                            for fld in child:
                                x = integer(fld.get("x"))
                                row_fields.append(_resolve_pivot_field_name(c_fields, x, f"RowField#{len(row_fields) + 1}"))
                        elif tag == "colFields":
                            for fld in child:
                                x = integer(fld.get("x"))
                                col_fields.append(_resolve_pivot_field_name(c_fields, x, f"ColField#{len(col_fields) + 1}"))
                        elif tag == "pageFields":
                            for pf in child:
                                x = integer(pf.get("fld"))
                                filter_fields.append(_resolve_pivot_field_name(c_fields, x, f"Filter#{len(filter_fields) + 1}"))
                        elif tag == "dataFields":
                            for df in child:
                                x = integer(df.get("fld"))
                                df_name = df.get("name") or _resolve_pivot_field_name(c_fields, x, f"Value#{len(value_fields) + 1}")
                                agg = df.get("subtotal") or "sum"
                                value_fields.append((df_name[:80], agg))

                if cache_id:
                    cache_to_pivots[cache_id].append(pid)
                raw_pivots.append({
                    "pid": pid,
                    "name": pv_name,
                    "sheet_name": sh.name,
                    "sheet_alias": sh.alias,
                    "location_ref": loc_ref or "Unknown",
                    "cache_id": cache_id,
                    "row_fields": tuple(row_fields),
                    "col_fields": tuple(col_fields),
                    "filter_fields": tuple(filter_fields),
                    "value_fields": tuple(value_fields),
                    "status": pv_status,
                    "status_note": status_note,
                    "part": rel.target,
                })

    # Finalize PivotDetails with shared cache peers and source/restriction status
    for rp in raw_pivots:
        cid = rp["cache_id"]
        c_info = caches.get(cid, {})
        peers = tuple(p for p in cache_to_pivots.get(cid, ()) if p != rp["pid"])
        src_kind = c_info.get("source_type", "unresolved")
        src_sheet_name = c_info.get("source_sheet_name")
        src_ref = c_info.get("source_ref")
        src_table = c_info.get("source_name")
        status = rp["status"]
        note = rp["status_note"]
        upstream: list[str] = []

        if c_info.get("external") or src_kind not in ("worksheet", "unresolved"):
            status = "unsupported" if src_kind in ("external", "consolidation") else "detected_only"
            note = f"External/non-worksheet cache source ({src_kind}); never refreshed or queried."
        elif src_sheet_name:
            s_hit = sheet_by_name.get(src_sheet_name.casefold())
            if s_hit is not None and not s_hit.accessible:
                status = "restricted"
                src_sheet_name = s_hit.alias
                src_ref = None
                note = "Source worksheet is hidden or protected; source coordinates are masked."
            else:
                upstream.append(f"{src_sheet_name}!{src_ref}" if src_ref else src_sheet_name)
        elif src_table:
            tbl_hit = table_lookup.get(src_table.casefold())
            if tbl_hit:
                src_kind = "table"
                src_sheet_name, src_ref = tbl_hit
                upstream.append(f"{src_sheet_name}!{src_ref} ({src_table})")
            else:
                src_kind = "table"
                upstream.append(src_table)
        elif overview.has_data_model:
            src_kind = "data_model"
            status = "unsupported"
            note = "Power Pivot / Data Model pivot source reported statically without loading model."

        pv = PivotDetail(
            pivot_id=rp["pid"],
            name=rp["name"],
            sheet_name=rp["sheet_name"],
            sheet_alias=rp["sheet_alias"],
            location_ref=rp["location_ref"],
            cache_id=cid,
            source_kind=src_kind,
            source_sheet=src_sheet_name,
            source_ref=src_ref,
            source_table=src_table,
            row_fields=rp["row_fields"],
            col_fields=rp["col_fields"],
            filter_fields=rp["filter_fields"],
            value_fields=rp["value_fields"],
            grouping_fields=tuple(c_info.get("groupings", ())),
            calculated_fields=tuple(c_info.get("calc_fields", ())),
            shared_cache_peers=peers,
            refresh_on_load=bool(c_info.get("refresh_on_load", False)),
            refreshed_by=str(c_info.get("refreshed_by", "")),
            refreshed_date_serial=str(c_info.get("refreshed_date", "")),
            record_count=c_info.get("record_count"),
            save_data=bool(c_info.get("save_data", True)),
            status=status,
            status_note=note,
            upstream_refs=tuple(upstream),
        )
        pivots.append(pv)
        objects.append(
            WorkbookObjectItem(
                object_id=pv.pivot_id,
                category="pivot_table",
                name=pv.name,
                sheet_name=pv.sheet_name,
                location_ref=pv.location_ref,
                status=pv.status,
                evidence_class="observed" if pv.status == "parsed" else ("unavailable" if pv.status == "restricted" else "partial"),
                detail=(
                    f"Source: {pv.source_sheet or pv.source_kind} · "
                    f"Rows: {len(pv.row_fields)} · Cols: {len(pv.col_fields)} · Values: {len(pv.value_fields)}"
                ),
                upstream_refs=pv.upstream_refs,
                metadata={"cache_id": pv.cache_id},
            )
        )

    # 3. Workbook-level VBA static inventory, Power Query, Data Model, External Connections
    for part_name, p_kind in sorted(reader.parts.items()):
        if (p_kind == "connection_parts" and not reader.workbook_protected
                and part_name in reader.linked("connections", "connection_parts")):
            # Ignore names, credentials, endpoints, command text and extension payloads.
            for ordinal, (_, entry) in enumerate(reader.spreadsheet(
                    part_name, "connections", track=("connection",)), start=1):
                if ordinal > 256:
                    reader.result.partial.add("connection_budget")
                    break
                code = integer(entry.get("type"))
                kind = {1: "ODBC", 4: "Web", 5: "OLE DB", 6: "Text", 100: "Extension"}.get(code, "Other")
                objects.append(WorkbookObjectItem(
                    object_id=f"CONN_{len(objects)}", category="external_connection",
                    name=f"{kind} · #{ordinal}", sheet_name="Workbook", location_ref="Connections",
                    status="parsed", evidence_class="observed",
                    detail=f"Static connection metadata · {kind}. No refresh or query execution.",
                    metadata={"type": code, "refresh_on_load": entry.get("refreshOnLoad") in ("1", "true")},
                ))
        if p_kind == "vba" and part_name in package.members:
            try:
                raw_vba = package.binary(part_name)
                modules = extract_vba_modules(raw_vba)
                for m_idx, (mod_name, mod_src) in enumerate(modules[:64], start=1):
                    line_cnt = len(mod_src.splitlines())
                    has_events = bool(re.search(r"(?im)^\s*(?:Private\s+)?Sub\s+(?:Workbook_|Worksheet_|Auto_)", mod_src))
                    objects.append(
                        WorkbookObjectItem(
                            object_id=f"VBA_{m_idx:03d}",
                            category="vba_module",
                            name=mod_name,
                            sheet_name="Workbook",
                            location_ref=part_name,
                            status="parsed",
                            evidence_class="observed",
                            detail=f"{line_cnt} lines (static only; never executed)" + (" · event handler" if has_events else ""),
                        )
                    )
            except AuditError as exc:
                objects.append(
                    WorkbookObjectItem(
                        object_id="VBA_PROTECTED",
                        category="vba_module",
                        name="vbaProject.bin",
                        sheet_name="Workbook",
                        location_ref=part_name,
                        status="restricted" if "protection" in exc.code else "detected_only",
                        evidence_class="partial",
                        detail=f"VBA project detected ({exc.code}; never executed)",
                    )
                )
        elif p_kind == "power_query":
            objects.append(
                WorkbookObjectItem(
                    object_id=f"PQ_{len(objects) + 1}",
                    category="power_query",
                    name="Power Query / Data Mashup",
                    sheet_name="Workbook",
                    location_ref=part_name,
                    status="detected_only",
                    evidence_class="observed",
                    detail="Static Power Query package detected (never executed or refreshed)",
                )
            )
        elif p_kind == "data_model":
            objects.append(
                WorkbookObjectItem(
                    object_id=f"DM_{len(objects) + 1}",
                    category="data_model",
                    name="Embedded Power Pivot / Data Model",
                    sheet_name="Workbook",
                    location_ref=part_name,
                    status="unsupported",
                    evidence_class="observed",
                    detail="Binary Data Model / xVelocity store detected; internal DAX tables are not parsed.",
                )
            )

    return objects, pivots, footprints
