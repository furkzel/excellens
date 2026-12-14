"""Incremental, cancellable, authorization-aware Universal Search (Ctrl+F)."""
from __future__ import annotations

from collections.abc import Callable
import threading

from src.extractor import MAX_COL, MAX_ROW, coord, hidden, integer, q

from .models import SearchHit, WorkbookIntelligence
from .session import WorkbookSession, cell_coord, format_cell_display


def search_workbook(
    session: WorkbookSession,
    intelligence: WorkbookIntelligence | None,
    query: str,
    *,
    scope: str = "workbook",  # "workbook" | "sheet"
    active_sheet: str | None = None,
    categories: set[str] | None = None,
    max_results: int = 400,
    cancel_event: threading.Event | None = None,
    on_batch: Callable[[list[SearchHit]], None] | None = None,
) -> list[SearchHit]:
    """Search authorized workbook structures, formulas, functions, objects, findings, and streamed cells."""
    term = (query or "").strip().casefold()
    if not term or session.overview is None:
        return []
    session.verify_source_unchanged()

    full_sheet = scope == "full_sheet"
    if full_sheet:
        if not active_sheet:
            return []
        scope = "sheet"
    overview = session.overview
    hits: list[SearchHit] = []
    seen_keys: set[tuple[str, str, str]] = set()
    batch: list[SearchHit] = []

    def _want(cat: str) -> bool:
        return not categories or cat in categories

    def _emit(hit: SearchHit) -> bool:
        key = (hit.category, hit.sheet_name, hit.location)
        if key in seen_keys:
            return len(hits) < max_results
        seen_keys.add(key)
        hits.append(hit)
        batch.append(hit)
        if len(batch) >= 25 and on_batch is not None:
            on_batch(list(batch))
            batch.clear()
        return len(hits) < max_results

    target_sheets = (
        [s for s in overview.sheets if s.name == active_sheet]
        if scope == "sheet" and active_sheet
        else list(overview.sheets)
    )
    target_names = {s.name for s in target_sheets}

    # Phase 1: Instant in-memory search across metadata, regions, objects, findings, and indexed formulas
    if _want("worksheet"):
        for sh in target_sheets:
            if cancel_event and cancel_event.is_set():
                return hits
            if term in sh.name.casefold():
                label = sh.restriction_reason if not sh.accessible else f"{sh.observed_rows:,}r x {sh.observed_cols}c"
                if not _emit(SearchHit("worksheet", sh.name, sh.name, sh.name, label)):
                    break

    if len(hits) < max_results and _want("region"):
        for sh in target_sheets:
            if not sh.accessible:
                continue
            for reg in sh.regions:
                if term in reg.name.casefold() or term in reg.cell_range.casefold() or term in reg.region_kind.casefold():
                    if not _emit(
                        SearchHit(
                            "region",
                            sh.name,
                            reg.cell_range,
                            reg.name,
                            f"{reg.region_kind} · {reg.row_count:,}r x {reg.col_count}c",
                            row=reg.first_row,
                            col=reg.first_col,
                        )
                    ):
                        break

    if len(hits) < max_results and _want("named_range") and scope == "workbook":
        for nr in overview.named_ranges:
            if any(not s.accessible and s.name.casefold() in nr.target.casefold() for s in overview.sheets):
                continue
            if term in nr.name.casefold() or term in nr.target.casefold():
                if not _emit(SearchHit("named_range", nr.scope, nr.target, nr.name, f"Scope: {nr.scope}")):
                    break

    if len(hits) < max_results and intelligence is not None:
        if _want("object"):
            for obj in intelligence.objects:
                if obj.status == "restricted":
                    continue
                if scope == "sheet" and obj.sheet_name != active_sheet:
                    continue
                if (
                    term in obj.name.casefold()
                    or term in obj.category.casefold()
                    or term in obj.location_ref.casefold()
                ):
                    if not _emit(SearchHit("object", obj.sheet_name, obj.location_ref, obj.name, obj.detail)):
                        break

        if len(hits) < max_results and _want("finding"):
            for f in intelligence.findings:
                if scope == "sheet" and f.sheet_name != active_sheet:
                    continue
                if (
                    term in f.title.casefold()
                    or term in f.detail.casefold()
                    or term in f.category.casefold()
                ):
                    if not _emit(
                        SearchHit(
                            "finding",
                            f.sheet_name,
                            f.coord or f.sheet_name,
                            f"[{f.severity.upper()}] {f.title}",
                            f.detail[:140],
                        )
                    ):
                        break

        if len(hits) < max_results and (_want("formula") or _want("function") or _want("reference")):
            for rec in intelligence.formula_records.values():
                if cancel_event and cancel_event.is_set():
                    break
                if rec.sheet_name not in target_names:
                    continue
                matched_cat: str | None = None
                if _want("function") and any(term in fn.casefold() for fn in rec.functions):
                    matched_cat = "function"
                elif _want("reference") and any(
                    term in ref.target_ref.casefold() or term in ref.source_sheet.casefold()
                    for ref in rec.refs
                ):
                    matched_cat = "reference"
                elif _want("formula") and term in rec.formula.casefold():
                    matched_cat = "formula"
                if matched_cat:
                    if not _emit(
                        SearchHit(
                            matched_cat,
                            rec.sheet_name,
                            rec.coord,
                            rec.formula[:100],
                            f"Cached: {rec.cached_display or '—'}",
                            row=rec.row,
                            col=rec.col,
                        )
                    ):
                        break

    # Phase 2: Incremental bounded streaming search over accessible cell values & formulas
    if len(hits) < max_results and (_want("cell_value") or _want("formula")) and session.reader is not None:
        scanned = 0
        max_scan_cells = session.limits.xml_nodes if full_sheet else 300_000
        for sh in target_sheets:
            if (cancel_event and cancel_event.is_set()) or len(hits) >= max_results or scanned >= max_scan_cells:
                break
            if not sh.accessible or not sh.part:
                continue
            def cells():
                if session.snapshot is not None:
                    snap = session.snapshot.get_sheet(sh.name)
                    if snap and snap.accessible:
                        for row_num, row in snap.iter_rows():
                            for cell in row:
                                yield row_num, cell.col, cell
                    return
                last_row = 0
                tags_by_ns: dict[str, tuple[str, str, str, str]] = {}

                with session.borrow_reader("interactive") as reader:
                    r_sh = reader.sheets[sh.index]
                    hidden_cols = {c for lo, hi in r_sh.hidden_columns for c in range(lo, hi + 1)}
                    for path_nodes, elem in reader.spreadsheet(
                        r_sh.part,
                        "worksheet",
                        retain=("sheetData/row",),
                        conditional={"sheetData/row": lambda attrs: not hidden(attrs)},
                    ):
                        if (cancel_event and cancel_event.is_set()) or len(hits) >= max_results or scanned >= max_scan_cells:
                            break
                        row_num = integer(elem.get("r"), 1, MAX_ROW) if "r" in elem.attrib else last_row + 1
                        if row_num is None or not last_row < row_num <= MAX_ROW:
                            break
                        last_row = row_num
                        if hidden(elem.attrib):
                            continue

                        ns = path_nodes[-1][1:].split("}", 1)[0]
                        tags = tags_by_ns.get(ns)
                        if tags is None:
                            tags = (q(ns, "c"), q(ns, "f"), q(ns, "v"), q(ns, "is"))
                            tags_by_ns[ns] = tags
                        c_tag, f_tag, v_tag, is_tag = tags
                        prev_col = 0

                        for child in elem:
                            if child.tag != c_tag:
                                continue
                            loc = coord(child.get("r")) if "r" in child.attrib else (row_num, prev_col + 1)
                            if not loc or loc[0] != row_num or not prev_col < loc[1] <= MAX_COL:
                                break
                            prev_col = loc[1]
                            if prev_col in hidden_cols:
                                continue
                            c_obj = reader.cell(ns, child, row_num, prev_col, f_tag, v_tag, is_tag)
                            if c_obj.kind == "blank" and c_obj.formula is None:
                                continue
                            yield row_num, prev_col, c_obj

            for row_num, prev_col, c_obj in cells():
                if scanned >= max_scan_cells or len(hits) >= max_results or (cancel_event and cancel_event.is_set()):
                    break
                scanned += 1
                disp = format_cell_display(c_obj.kind, c_obj.value, c_obj.raw_numeric)
                f_txt = str(c_obj.formula or "")
                c_str = cell_coord(row_num, prev_col)
                if _want("formula") and f_txt and term in f_txt.casefold():
                    if not _emit(
                        SearchHit(
                            "formula",
                            sh.name,
                            c_str,
                            f"={f_txt}" if not f_txt.startswith("=") else f_txt,
                            disp or "—",
                            row=row_num,
                            col=prev_col,
                        )
                    ):
                        break
                elif _want("cell_value") and (term in disp.casefold() or (c_obj.raw_numeric and term in c_obj.raw_numeric.casefold())):
                    if not _emit(
                        SearchHit(
                            "cell_value",
                            sh.name,
                            c_str,
                            disp[:100],
                            f"{c_obj.kind} · {sh.name}!{c_str}",
                            row=row_num,
                            col=prev_col,
                        )
                    ):
                        break

    if batch and on_batch is not None and not (cancel_event and cancel_event.is_set()):
        on_batch(list(batch))
        batch.clear()
    session.verify_source_unchanged()
    return hits
