"""Unified formula intelligence, external metadata masking, lineage, and graph theory."""
from __future__ import annotations

from collections import Counter, defaultdict, deque
import html
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
from typing import Any
from urllib.parse import unquote, urlparse

from src.extractor import (
    MAIN,
    MAX_COL,
    MAX_ROW,
    PKG_REL,
    coord,
    integer,
    local,
    paths,
    q,
    rectangle,
    relation_id,
)
from src.formulas import (
    DYNAMIC,
    QUAL,
    graph_stats,
    shape,
    structured_ref,
    unquote_sheet,
)
from src.security import AuditError, relationship_part, resolve_target
from src.storage import is_disconnected

from .models import (
    CellInfo,
    DependencyEdge,
    ExternalLinkItem,
    FormulaRefItem,
    FormulaRecord,
    GraphBottleneckItem,
    GraphMetrics,
    GraphPathResult,
    LineageEdge,
    LineageGraph,
    LineageNode,
    NamedRangeInfo,
    PivotDetail,
    RegionDependencyEdge,
    SheetSummary,
    WorkbookIntelligence,
    WorkbookObjectItem,
    WorkbookOverview,
)

_EXT_PREFIX_RE = re.compile(r"^\[([^\]]+)\](.*)$")
_NAMED_A1_RE = re.compile(r"\$?[A-Za-z]{1,3}\$?[1-9]\d{0,6}(?::\$?[A-Za-z]{1,3}\$?[1-9]\d{0,6})?$")
_NAMED_FULL_COL_RE = re.compile(r"\$?[A-Za-z]{1,3}:\$?[A-Za-z]{1,3}$")
_NAMED_FULL_ROW_RE = re.compile(r"\$?[1-9]\d{0,6}:\$?[1-9]\d{0,6}$")
_WIN_ABS_RE = re.compile(r"^[A-Za-z]:[\\/]")


def _col_letter(col_idx: int) -> str:
    if col_idx <= 0:
        return ""
    chars: list[str] = []
    n = col_idx
    while n > 0:
        n, rem = divmod(n - 1, 26)
        chars.append(chr(65 + rem))
    return "".join(reversed(chars))


def _cell_coord(row: int, col: int) -> str:
    return f"{_col_letter(col)}{row}"


def format_range_label(
    first: tuple[int, int] | None,
    last: tuple[int, int] | None,
    fallback: str = "",
) -> str:
    if first is None:
        return fallback
    if last is None or last == first:
        return _cell_coord(first[0], first[1])
    if first[0] == 1 and last[0] == MAX_ROW:
        return f"{_col_letter(first[1])}:{_col_letter(last[1])}"
    if first[1] == 1 and last[1] == MAX_COL:
        return f"{first[0]}:{last[0]}"
    return f"{_cell_coord(first[0], first[1])}:{_cell_coord(last[0], last[1])}"


def check_source_unchanged(path: Path, overview: WorkbookOverview) -> None:
    """Abort safely if the source workbook changed on disk after Stage 1 opening."""
    if overview.source_mtime_ns <= 0 and overview.source_size_snapshot <= 0:
        return
    try:
        st = path.stat()
    except OSError as exc:
        raise AuditError("network_unavailable" if is_disconnected(exc) else "source_changed", 2) from exc
    if st.st_mtime_ns != overview.source_mtime_ns or st.st_size != overview.source_size_snapshot:
        raise AuditError("source_changed", 2)


def mask_external_target(raw: str) -> tuple[str, str]:
    """Return (workbook_identity, masked_target) without disclosing local/UNC paths."""
    cleaned = unquote(str(raw or "").strip())
    if not cleaned:
        return "External target", "[unspecified]"

    lower = cleaned.lower()
    if lower.startswith(("http://", "https://")):
        parsed = urlparse(cleaned)
        name = PurePosixPath(parsed.path).name or parsed.netloc or "Web link"
        host = parsed.netloc or "host"
        return name, f"{parsed.scheme}://{host}/.../{name}" if name != host else f"{parsed.scheme}://{host}"

    if lower.startswith("file:///"):
        cleaned = cleaned[8:]
    elif lower.startswith("file://"):
        cleaned = "\\\\" + cleaned[7:].replace("/", "\\")

    if cleaned.startswith("\\\\") or cleaned.startswith("//"):
        name = PureWindowsPath(cleaned).name or cleaned.strip("\\/") or "Network workbook"
        return name, f"[network-path]/{name}"

    if _WIN_ABS_RE.match(cleaned) or cleaned.startswith("/"):
        name = PureWindowsPath(cleaned).name if "\\" in cleaned or _WIN_ABS_RE.match(cleaned) else PurePosixPath(cleaned).name
        name = name or "External workbook"
        return name, f"[local-path]/{name}"

    name = PureWindowsPath(cleaned).name if "\\" in cleaned else PurePosixPath(cleaned).name
    return name or cleaned, cleaned


def _read_raw_rels(package, owner: str) -> dict[str, tuple[str, str, str]]:
    """Read raw (kind, target, target_mode) from an OOXML .rels part without resolving external URLs."""
    rels_part = relationship_part(owner) if owner else "_rels/.rels"
    out: dict[str, tuple[str, str, str]] = {}
    if rels_part not in package.members:
        return out
    for _, e in package.records(
        rels_part,
        {q(PKG_REL, "Relationships")},
        track=paths(PKG_REL, ("Relationship",)),
    ):
        rid = e.get("Id", "")
        if not rid:
            continue
        raw_type = e.get("Type", "")
        kind = raw_type.rsplit("/", 1)[-1] if "/" in raw_type else raw_type
        target = e.get("Target", "")
        mode = e.get("TargetMode", "Internal")
        out[rid] = (kind, target, mode)
    return out


def extract_ooxml_external_metadata(
    package,
    reader,
    overview: WorkbookOverview,
) -> tuple[dict[int, tuple[str, str]], list[ExternalLinkItem]]:
    """Extract masked OOXML external link identities, connections, Power Query, and accessible hyperlinks."""
    ext_index_map: dict[int, tuple[str, str]] = {}
    items: list[ExternalLinkItem] = []

    if reader.workbook and not reader.workbook_protected:
        wb_rels = _read_raw_rels(package, reader.workbook)
        ext_rids: list[str] = []
        for _, e in reader.spreadsheet(
            reader.workbook,
            "workbook",
            track=("externalReferences/externalReference",),
        ):
            rid = relation_id(e)
            if rid:
                ext_rids.append(rid)

        for idx, rid in enumerate(ext_rids, start=1):
            rel = wb_rels.get(rid)
            if not rel:
                ext_index_map[idx] = (f"External Link #{idx}", "[unresolved relationship]")
                items.append(
                    ExternalLinkItem(
                        workbook_identity=f"External Link #{idx}",
                        masked_target="[unresolved relationship]",
                        link_type="unresolved_external",
                        referring_sheet="Workbook",
                        ref_count=0,
                        resolution_status="unresolved",
                        detail="workbook.xml externalReference target is missing",
                    )
                )
                continue

            _, target, mode = rel
            if mode == "External":
                ident, masked = mask_external_target(target)
                ext_index_map[idx] = (ident, masked)
                items.append(
                    ExternalLinkItem(
                        workbook_identity=ident,
                        masked_target=masked,
                        link_type="external_workbook",
                        referring_sheet="Workbook",
                        ref_count=0,
                        resolution_status="detected_unverified",
                        detail=f"OOXML externalReference #{idx}",
                    )
                )
                continue

            ext_part = resolve_target(reader.workbook, target)
            found_target = ""
            if ext_part in package.members:
                ext_rels = _read_raw_rels(package, ext_part)
                for _, e in package.records(
                    ext_part,
                    {q(ns, "externalLink") for ns in MAIN},
                    track={
                        tuple(q(ns, seg) for seg in p.split("/"))
                        for ns in MAIN
                        for p in ("externalBook", "oleLink", "ddeLink")
                    },
                ):
                    sub_rid = relation_id(e)
                    if sub_rid and sub_rid in ext_rels:
                        found_target = ext_rels[sub_rid][1]
                        break
                if not found_target:
                    for kind, sub_tgt, sub_mode in ext_rels.values():
                        if sub_mode == "External" or "externalLinkPath" in kind:
                            found_target = sub_tgt
                            break
            if found_target:
                ident, masked = mask_external_target(found_target)
            else:
                ident = f"External Link #{idx}"
                masked = ext_part or f"[externalLink#{idx}]"
            ext_index_map[idx] = (ident, masked)
            items.append(
                ExternalLinkItem(
                    workbook_identity=ident,
                    masked_target=masked,
                    link_type="external_workbook",
                    referring_sheet="Workbook",
                    ref_count=0,
                    resolution_status="detected_unverified",
                    detail=f"OOXML externalLink #{idx} (never opened)",
                )
            )

        # Data connections (xl/connections.xml)
        conn_parts = [p for p, kind in reader.parts.items() if kind == "connection_parts" and p in package.members]
        for c_part in conn_parts[:4]:
            for path_nodes, e in package.records(
                c_part,
                {q(ns, "connections") for ns in MAIN},
                track={tuple(q(ns, "connection")) for ns in MAIN},
            ):
                cname = (e.get("name") or e.get("id") or "Connection")[:120]
                ctype = e.get("type", "")
                items.append(
                    ExternalLinkItem(
                        workbook_identity=cname,
                        masked_target="[external data connection]",
                        link_type="external_connection",
                        referring_sheet="Workbook",
                        ref_count=1,
                        resolution_status="metadata_only",
                        detail=f"connections.xml (type={ctype or 'unknown'}; not refreshed)",
                    )
                )

        # Power Query / Data Mashup metadata
        if overview.has_power_query:
            items.append(
                ExternalLinkItem(
                    workbook_identity="Power Query / Data Mashup",
                    masked_target="[embedded customXml mashup]",
                    link_type="power_query",
                    referring_sheet="Workbook",
                    ref_count=max(1, reader.counts.get("power_query", 1)),
                    resolution_status="metadata_only",
                    detail="Power Query definition detected statically (never executed)",
                )
            )

        # External hyperlinks on accessible sheets only
        for sh_sum in overview.sheets:
            if not sh_sum.accessible or not sh_sum.part:
                continue
            sh_rels = _read_raw_rels(package, sh_sum.part)
            ext_links = [
                tgt for kind, tgt, mode in sh_rels.values()
                if mode == "External" and kind == "hyperlink" and tgt
            ]
            if ext_links:
                seen_h: dict[str, int] = Counter()
                for tgt in ext_links[:200]:
                    ident, masked = mask_external_target(tgt)
                    seen_h[(ident, masked)] += 1
                for (ident, masked), cnt in seen_h.items():
                    items.append(
                        ExternalLinkItem(
                            workbook_identity=ident,
                            masked_target=masked,
                            link_type="hyperlink",
                            referring_sheet=sh_sum.name,
                            ref_count=cnt,
                            resolution_status="metadata_only",
                            detail="Worksheet external hyperlink (not followed)",
                        )
                    )

    return ext_index_map, items


def _parse_external_token(
    raw_sheet: str,
    raw_ref: str,
    ext_index_map: dict[int, tuple[str, str]],
) -> tuple[str, str, str]:
    """Return (workbook_identity, masked_ref_label, resolution_status) from an external qualifier."""
    m = _EXT_PREFIX_RE.match(raw_sheet.strip())
    if m:
        book_tok = m.group(1).strip()
        rem_sheet = m.group(2).strip()
    else:
        book_tok = raw_sheet.strip()
        rem_sheet = ""

    if book_tok.isdigit():
        idx = int(book_tok)
        if idx in ext_index_map:
            wb_ident, _ = ext_index_map[idx]
        else:
            wb_ident = f"External Link #{idx}"
        status = "detected_unverified"
    else:
        wb_ident, _ = mask_external_target(book_tok)
        status = "detected_unverified" if wb_ident else "unresolved"

    ref_part = f"{rem_sheet}!{raw_ref}" if rem_sheet and raw_ref else (rem_sheet or raw_ref)
    label = f"[{wb_ident}]{ref_part}" if ref_part else f"[{wb_ident}]"
    return wb_ident or "External Workbook", label, status


def _resolve_named_range_target(
    token: str,
    qualifier: str | None,
    current_sheet: SheetSummary,
    sheet_lookup: dict[str, SheetSummary],
    named_lookup: dict[tuple[str | None, str], NamedRangeInfo],
) -> tuple[SheetSummary | None, str, tuple[int, int] | None, tuple[int, int] | None, str]:
    """Statically resolve a defined name when it targets a concrete A1/range/full-row/col reference."""
    scope_name = current_sheet.name
    if qualifier:
        q_unq = unquote_sheet(qualifier)
        q_sh = sheet_lookup.get(q_unq.casefold())
        if q_sh is not None:
            scope_name = q_sh.name

    nr = named_lookup.get((scope_name.casefold(), token.casefold()))
    if nr is None:
        nr = named_lookup.get((None, token.casefold()))
    if nr is None:
        return None, token, None, None, "unresolved"

    target = nr.target.strip().lstrip("=")
    if "[" in target and "]" in target:
        return None, f"{token} ({target})", None, None, "external_unverified"

    target_sheet: SheetSummary | None = None
    if match := QUAL.match(target):
        sh_raw = unquote_sheet(match[1])
        target_sheet = sheet_lookup.get(sh_raw.casefold())
        if target_sheet is None:
            return None, f"{token} ({sh_raw})", None, None, "unresolved"
        if not target_sheet.accessible:
            return target_sheet, f"{token} -> {target_sheet.alias}", None, None, "restricted"
        rem = target[match.end():].strip()
    else:
        target_sheet = sheet_lookup.get(nr.scope.casefold()) if nr.scope != "Workbook" else current_sheet
        rem = target

    if _NAMED_A1_RE.fullmatch(rem):
        bounds = rectangle(rem)
        if bounds:
            r1, c1, r2, c2 = bounds
            first = (r1, c1)
            last = (r2, c2) if (r1, c1) != (r2, c2) else None
            return target_sheet, format_range_label(first, last, rem), first, last, "resolved"
    if _NAMED_FULL_COL_RE.fullmatch(rem):
        left, _, right = rem.partition(":")
        a, b = coord(left.replace("$", "") + "1"), coord(right.replace("$", "") + "1")
        if a and b:
            c1, c2 = min(a[1], b[1]), max(a[1], b[1])
            return target_sheet, rem.replace("$", ""), (1, c1), (MAX_ROW, c2), "resolved"
    if _NAMED_FULL_ROW_RE.fullmatch(rem):
        left, _, right = rem.partition(":")
        a, b = coord("A" + left.replace("$", "")), coord("A" + right.replace("$", ""))
        if a and b:
            r1, r2 = min(a[0], b[0]), max(a[0], b[0])
            return target_sheet, rem.replace("$", ""), (r1, 1), (r2, MAX_COL), "resolved"

    return target_sheet, f"{token} ({nr.target[:48]})", None, None, "unresolved"


def analyze_formula_cell(
    *,
    formula: str,
    direct_shape=None,
    sheet: SheetSummary,
    row: int,
    col: int,
    formula_kind: str = "normal",
    origin: tuple[int, int] | None = None,
    shift: tuple[int, int] = (0, 0),
    cached_display: str = "",
    has_cached_value: bool = True,
    cell_kind: str = "formula",
    sheet_lookup: dict[str, SheetSummary] | None = None,
    named_lookup: dict[tuple[str | None, str], NamedRangeInfo] | None = None,
    table_index: dict[str, list[tuple[Any, Any]]] | None = None,
    reader_sheet_obj: Any = None,
    ext_index_map: dict[int, tuple[str, str]] | None = None,
) -> FormulaRecord:
    """Parse one formula statically into compact, direction-explicit references."""
    sheet_lookup = sheet_lookup or {}
    named_lookup = named_lookup or {}
    table_index = table_index or {}
    ext_index_map = ext_index_map or {}
    pos_origin = origin or (row, col)
    if direct_shape is not None and shift == (0, 0):
        from hashlib import blake2b
        from src.formulas import Reference, Shape
        template, links, fn, operator = direct_shape
        parsed = Shape(tuple(Reference(name, "range" if last else "cell", first, last)
                             for name, first, last in links),
                       {fn: 1} if fn else {}, set(), int(bool(fn)),
                       blake2b(template.encode(), digest_size=16).digest(), operator)
    else:
        parsed = shape(formula, pos_origin, shift)
    reasons = set(parsed.reasons)
    if formula_kind not in ("normal", "shared"):
        reasons.add("array_or_table")

    refs_out: list[FormulaRefItem] = []

    # 1. Cell and range references from shape.refs
    for ref in parsed.refs:
        if ref.kind in ("full_column", "full_row"):
            continue  # handled via symbols with exact column/row bounds
        if ref.sheet is None:
            tgt_sheet = sheet
        else:
            tgt_raw = unquote_sheet(ref.sheet)
            tgt_sheet = sheet_lookup.get(tgt_raw.casefold())
            if tgt_sheet is None:
                refs_out.append(
                    FormulaRefItem(
                        ref_kind="dynamic_or_unresolved",
                        source_sheet=tgt_raw,
                        target_ref=format_range_label(ref.first, ref.last),
                        first=ref.first,
                        last=ref.last,
                        resolution_status="unresolved",
                        raw_token=f"{tgt_raw}!{format_range_label(ref.first, ref.last)}",
                    )
                )
                reasons.add("missing_sheet")
                continue

        if not tgt_sheet.accessible:
            # Never disclose restricted sheet coordinates or contents beyond alias
            refs_out.append(
                FormulaRefItem(
                    ref_kind="restricted_ref",
                    source_sheet=tgt_sheet.alias,
                    target_ref="Restricted scope",
                    first=None,
                    last=None,
                    resolution_status="restricted",
                    raw_token=tgt_sheet.alias,
                )
            )
            reasons.add("restricted_sheet")
            continue

        is_cross = tgt_sheet.name != sheet.name
        is_range = ref.kind == "range" or (ref.last is not None and ref.last != ref.first)
        r_kind = (
            ("cross_sheet_range" if is_range else "cross_sheet_cell")
            if is_cross
            else ("internal_range" if is_range else "internal_cell")
        )
        lbl = format_range_label(ref.first, ref.last)
        refs_out.append(
            FormulaRefItem(
                ref_kind=r_kind,
                source_sheet=tgt_sheet.name,
                target_ref=lbl,
                first=ref.first,
                last=ref.last,
                resolution_status="resolved",
                raw_token=f"{tgt_sheet.name}!{lbl}" if is_cross else lbl,
            )
        )

    # 2. Symbols: full_ref, named, structured, external, three_d
    for sym in parsed.symbols:
        sym_kind = sym[0]
        if sym_kind == "full_ref":
            _, sh_raw, span_tok = sym
            if sh_raw is None:
                tgt_sheet = sheet
            else:
                unq = unquote_sheet(sh_raw)
                tgt_sheet = sheet_lookup.get(unq.casefold())
                if tgt_sheet is None:
                    refs_out.append(
                        FormulaRefItem(
                            ref_kind="dynamic_or_unresolved",
                            source_sheet=unq,
                            target_ref=span_tok,
                            resolution_status="unresolved",
                            raw_token=f"{unq}!{span_tok}",
                        )
                    )
                    continue
            if not tgt_sheet.accessible:
                refs_out.append(
                    FormulaRefItem(
                        ref_kind="restricted_ref",
                        source_sheet=tgt_sheet.alias,
                        target_ref="Restricted scope",
                        resolution_status="restricted",
                        raw_token=tgt_sheet.alias,
                    )
                )
                continue
            left, _, right = span_tok.replace("$", "").partition(":")
            first = last = None
            if left.isalpha() and right.isalpha():
                a, b = coord(left + "1"), coord(right + "1")
                if a and b:
                    first = (1, min(a[1], b[1]))
                    last = (MAX_ROW, max(a[1], b[1]))
            elif left.isdigit() and right.isdigit():
                a, b = coord("A" + left), coord("A" + right)
                if a and b:
                    first = (min(a[0], b[0]), 1)
                    last = (max(a[0], b[0]), MAX_COL)
            is_cross = tgt_sheet.name != sheet.name
            refs_out.append(
                FormulaRefItem(
                    ref_kind="cross_sheet_range" if is_cross else "internal_range",
                    source_sheet=tgt_sheet.name,
                    target_ref=span_tok.replace("$", ""),
                    first=first,
                    last=last,
                    resolution_status="resolved",
                    raw_token=f"{tgt_sheet.name}!{span_tok}" if is_cross else span_tok,
                )
            )

        elif sym_kind == "external":
            _, sh_raw, ref_tok = sym
            wb_ident, label, status = _parse_external_token(sh_raw or "", ref_tok or "", ext_index_map)
            refs_out.append(
                FormulaRefItem(
                    ref_kind="external_ref",
                    source_sheet=wb_ident,
                    target_ref=label,
                    resolution_status=status,
                    external_workbook=wb_ident,
                    raw_token=label,
                )
            )

        elif sym_kind == "three_d":
            _, sh_raw, ref_tok = sym
            refs_out.append(
                FormulaRefItem(
                    ref_kind="dynamic_or_unresolved",
                    source_sheet=sh_raw or "3D Range",
                    target_ref=f"{sh_raw}!{ref_tok}" if ref_tok else (sh_raw or "3D Range"),
                    resolution_status="unresolved",
                    raw_token=f"{sh_raw}!{ref_tok}",
                )
            )

        elif sym_kind == "named":
            _, qual, tok = sym
            tgt_sheet, tgt_lbl, first, last, status = _resolve_named_range_target(
                tok, qual, sheet, sheet_lookup, named_lookup
            )
            if status == "external_unverified":
                wb_ident, label, st_ext = _parse_external_token(tgt_lbl, "", ext_index_map)
                refs_out.append(
                    FormulaRefItem(
                        ref_kind="external_ref",
                        source_sheet=wb_ident,
                        target_ref=label,
                        resolution_status=st_ext,
                        external_workbook=wb_ident,
                        raw_token=tok,
                    )
                )
            elif status == "restricted" and tgt_sheet is not None:
                refs_out.append(
                    FormulaRefItem(
                        ref_kind="restricted_ref",
                        source_sheet=tgt_sheet.alias,
                        target_ref="Restricted scope",
                        resolution_status="restricted",
                        raw_token=tok,
                    )
                )
            else:
                refs_out.append(
                    FormulaRefItem(
                        ref_kind="named_range",
                        source_sheet=tgt_sheet.name if tgt_sheet else (qual or sheet.name),
                        target_ref=tgt_lbl,
                        first=first,
                        last=last,
                        resolution_status=status,
                        raw_token=tok,
                    )
                )
                if status == "resolved":
                    reasons.discard("named")

        elif sym_kind == "structured":
            _, _, raw_tok = sym
            resolved_ref = None
            if table_index and reader_sheet_obj is not None:
                resolved_ref = structured_ref(raw_tok, reader_sheet_obj, (row, col), table_index)
            if resolved_ref is not None:
                tgt_sheet = sheet_lookup.get((resolved_ref.sheet or "").casefold(), sheet)
                if not tgt_sheet.accessible:
                    refs_out.append(
                        FormulaRefItem(
                            ref_kind="restricted_ref",
                            source_sheet=tgt_sheet.alias,
                            target_ref="Restricted scope",
                            resolution_status="restricted",
                            raw_token=raw_tok,
                        )
                    )
                else:
                    lbl = format_range_label(resolved_ref.first, resolved_ref.last, raw_tok)
                    refs_out.append(
                        FormulaRefItem(
                            ref_kind="structured_table",
                            source_sheet=tgt_sheet.name,
                            target_ref=f"{raw_tok} ({lbl})",
                            first=resolved_ref.first,
                            last=resolved_ref.last,
                            resolution_status="resolved",
                            raw_token=raw_tok,
                        )
                    )
                    reasons.discard("structured")
            else:
                refs_out.append(
                    FormulaRefItem(
                        ref_kind="structured_table",
                        source_sheet=sheet.name,
                        target_ref=raw_tok,
                        resolution_status="unresolved",
                        raw_token=raw_tok,
                    )
                )

    # 3. Dynamic functions or spill / implicit intersection
    dyn_funcs = sorted(fn for fn in parsed.functions if fn in DYNAMIC)
    if dyn_funcs or "dynamic" in reasons or "spill" in reasons:
        label = ", ".join(dyn_funcs) if dyn_funcs else ("spill #" if "spill" in reasons else "dynamic @")
        refs_out.append(
            FormulaRefItem(
                ref_kind="dynamic_or_unresolved",
                source_sheet="Dynamic / Spill",
                target_ref=label,
                resolution_status="dynamic",
                raw_token=label,
            )
        )

    fn_list = tuple(sorted(k for k in parsed.functions if k != "other"))
    if "other" in parsed.functions:
        fn_list = fn_list + ("other",)

    return FormulaRecord(
        sheet_name=sheet.name,
        row=row,
        col=col,
        coord=_cell_coord(row, col),
        formula=formula if formula.startswith("=") else f"={formula}",
        cached_display=cached_display,
        has_cached_value=has_cached_value,
        kind=cell_kind,
        formula_kind=formula_kind,
        functions=fn_list,
        depth=parsed.depth,
        signature_hex=parsed.signature.hex(),
        refs=tuple(refs_out),
        unresolved_reasons=tuple(sorted(reasons)),
    )


def analyze_single_formula_for_inspector(
    cell: CellInfo,
    sheet: SheetSummary,
    overview: WorkbookOverview,
    intelligence: WorkbookIntelligence | None,
) -> FormulaRecord | None:
    """Return cached FormulaRecord or analyze on demand for the selected formula cell."""
    if cell.formula is None:
        return None
    if intelligence is not None:
        rec = intelligence.formula_records.get((sheet.name, cell.row, cell.col))
        if rec is not None:
            return rec

    sheet_lookup = {s.name.casefold(): s for s in overview.sheets}
    named_lookup = {
        ((None if nr.scope == "Workbook" else nr.scope.casefold()), nr.name.casefold()): nr
        for nr in overview.named_ranges
    }
    ext_map = intelligence.external_index_map if intelligence else {}
    return analyze_formula_cell(
        formula=cell.formula,
        sheet=sheet,
        row=cell.row,
        col=cell.col,
        cached_display=cell.display,
        has_cached_value=cell.has_cached_value,
        cell_kind=cell.kind,
        sheet_lookup=sheet_lookup,
        named_lookup=named_lookup,
        ext_index_map=ext_map,
    )


def compute_graph_metrics(
    overview: WorkbookOverview,
    edges: list[DependencyEdge],
    coverage: str,
) -> GraphMetrics:
    """Compute degree analysis, Kosaraju SCCs, condensed DAG depth, reach, and L->R layers."""
    internal_kinds = {"cross_sheet", "named_range", "structured_table"}
    vertices = [s.name for s in overview.sheets if s.accessible]
    vertex_set = set(vertices)

    in_deg: dict[str, int] = dict.fromkeys(vertices, 0)
    out_deg: dict[str, int] = dict.fromkeys(vertices, 0)
    w_in: dict[str, int] = dict.fromkeys(vertices, 0)
    w_out: dict[str, int] = dict.fromkeys(vertices, 0)
    agg_edges: dict[tuple[str, str], int] = defaultdict(int)

    for e in edges:
        if e.edge_kind not in internal_kinds:
            continue
        if e.source_sheet not in vertex_set or e.target_sheet not in vertex_set:
            continue
        if e.source_sheet == e.target_sheet:
            continue
        agg_edges[(e.source_sheet, e.target_sheet)] += e.ref_count

    unique_pairs = list(agg_edges.keys())
    for src, tgt in unique_pairs:
        cnt = agg_edges[(src, tgt)]
        out_deg[src] += 1
        in_deg[tgt] += 1
        w_out[src] += cnt
        w_in[tgt] += cnt

    forward, reverse, cycles, dag_depth = graph_stats(vertices, unique_pairs)

    # Condense SCCs into a DAG so cycles still receive deterministic longest-path depth & L->R layers
    comp_of: dict[str, int] = {}
    comps: list[tuple[str, ...]] = []
    in_cycle = set()
    for cyc in cycles:
        cid = len(comps)
        comps.append(tuple(sorted(cyc)))
        for v in cyc:
            comp_of[v] = cid
            in_cycle.add(v)
    for v in vertices:
        if v not in comp_of:
            comp_of[v] = len(comps)
            comps.append((v,))

    c_adj: dict[int, set[int]] = {i: set() for i in range(len(comps))}
    c_indeg: dict[int, int] = dict.fromkeys(range(len(comps)), 0)
    for src, tgt in unique_pairs:
        cs, ct = comp_of[src], comp_of[tgt]
        if cs != ct and ct not in c_adj[cs]:
            c_adj[cs].add(ct)
            c_indeg[ct] += 1

    dist: dict[int, int] = dict.fromkeys(range(len(comps)), 0)
    parent_c: dict[int, int | None] = dict.fromkeys(range(len(comps)), None)
    q_dag: deque[int] = deque(i for i in range(len(comps)) if c_indeg[i] == 0)
    while q_dag:
        u = q_dag.popleft()
        for v in sorted(c_adj[u]):
            if dist[u] + 1 > dist[v]:
                dist[v] = dist[u] + 1
                parent_c[v] = u
            c_indeg[v] -= 1
            if c_indeg[v] == 0:
                q_dag.append(v)

    layers: dict[str, int] = {}
    for cid, members in enumerate(comps):
        for m in members:
            layers[m] = dist[cid]

    # Longest chain path (in condensed components)
    longest_len = dag_depth if dag_depth is not None else (max(dist.values()) if dist else 0)
    longest_path: tuple[str, ...] = ()
    if comps and unique_pairs:
        best_c = max(dist, key=lambda k: dist[k])
        chain_names: list[str] = []
        cur: int | None = best_c
        while cur is not None:
            m_lbl = comps[cur][0] if len(comps[cur]) == 1 else f"[Cycle: {', '.join(comps[cur][:2])}]"
            chain_names.append(m_lbl)
            cur = parent_c[cur]
        chain_names.reverse()
        if len(chain_names) > 1:
            longest_path = tuple(chain_names)

    # Downstream reachability per vertex
    reach: dict[str, int] = {}
    for v in vertices:
        visited: set[str] = set()
        dq = deque(forward.get(v, ()))
        while dq:
            nxt = dq.popleft()
            if nxt != v and nxt not in visited:
                visited.add(nxt)
                dq.extend(forward.get(nxt, ()))
        reach[v] = len(visited)

    top_infl = tuple(
        sorted(
            ((v, reach[v], w_out[v]) for v in vertices if reach[v] > 0 or w_out[v] > 0),
            key=lambda x: (-x[1], -x[2], x[0]),
        )[:5]
    )

    most_ref = max(((v, w_out[v]) for v in vertices if w_out[v] > 0), key=lambda x: (x[1], x[0]), default=None)
    most_dep = max(((v, w_in[v]) for v in vertices if w_in[v] > 0), key=lambda x: (x[1], x[0]), default=None)

    return GraphMetrics(
        node_count=len(vertices),
        edge_count=len(unique_pairs),
        total_ref_count=sum(agg_edges.values()),
        in_degree=in_deg,
        out_degree=out_deg,
        weighted_in=w_in,
        weighted_out=w_out,
        scc_groups=tuple(tuple(sorted(c)) for c in cycles),
        longest_chain_length=longest_len,
        longest_chain_path=longest_path,
        most_referenced_sheet=most_ref,
        most_dependent_sheet=most_dep,
        downstream_reach=reach,
        top_influential=top_infl,
        layers=layers,
        coverage=coverage,
    )


def _match_reverse_dependents(
    intelligence: WorkbookIntelligence,
    sheet_name: str,
    row: int,
    col: int,
) -> list[tuple[str, int, int]]:
    """Find formula cells referencing (sheet_name, row, col) directly or via compact range."""
    hits: dict[tuple[str, int, int], None] = {}
    for dep in intelligence.reverse_index.get((sheet_name, row, col), ()):
        hits[dep] = None
    for r1, c1, r2, c2, dep_sh, dep_r, dep_c in intelligence.range_reverse_index.get(sheet_name, ()):
        if r1 <= row <= r2 and c1 <= col <= c2:
            hits[(dep_sh, dep_r, dep_c)] = None
    return list(hits.keys())


def build_cell_lineage(
    overview: WorkbookOverview,
    intelligence: WorkbookIntelligence,
    focus_sheet: str,
    focus_row: int,
    focus_col: int,
    *,
    max_upstream_depth: int = 2,
    max_downstream_depth: int = 2,
    max_nodes: int = 64,
    extra_reverse_records: list[FormulaRecord] | None = None,
) -> LineageGraph:
    """Build bounded Precedent -> Focus -> Dependent cell lineage graph without full-workbook expansion."""
    focus_coord = _cell_coord(focus_row, focus_col)
    focus_key = (focus_sheet, focus_row, focus_col)
    focus_rec = intelligence.formula_records.get(focus_key)

    sh_obj = next((s for s in overview.sheets if s.name == focus_sheet), None)
    if sh_obj is not None and not sh_obj.accessible:
        return LineageGraph(
            focus_sheet=focus_sheet,
            focus_coord=focus_coord,
            focus_formula=None,
            nodes=(),
            edges=(),
            direct_precedents=(),
            direct_dependents=(),
            impacted_sheets=(),
            is_complete_reverse=False,
            coverage_note="Restricted worksheet cannot be inspected.",
        )

    nodes: dict[str, LineageNode] = {}
    edges_map: dict[tuple[str, str, str], LineageEdge] = {}

    def _cell_nid(sh: str, r: int, c: int) -> str:
        return f"cell:{sh}!{r},{c}"

    focus_nid = _cell_nid(focus_sheet, focus_row, focus_col)
    nodes[focus_nid] = LineageNode(
        node_id=focus_nid,
        sheet_name=focus_sheet,
        coord_label=focus_coord,
        display_label=f"{focus_sheet}!{focus_coord}",
        node_kind="focus",
        formula=focus_rec.formula if focus_rec else None,
        cached_display=focus_rec.cached_display if focus_rec else "",
        has_cached_value=focus_rec.has_cached_value if focus_rec else True,
        depth=0,
        is_focus=True,
        resolution_status="resolved",
    )

    # Bounded upstream traversal (Precedents -> Focus)
    cycle_path: list[str] = []
    visited_up: set[tuple[str, int, int]] = {focus_key}
    up_queue: deque[tuple[str, int, int, int]] = deque([(focus_sheet, focus_row, focus_col, 0)])

    while up_queue and len(nodes) < max_nodes:
        cur_sh, cur_r, cur_c, depth = up_queue.popleft()
        cur_rec = intelligence.formula_records.get((cur_sh, cur_r, cur_c))
        if cur_rec is None or depth >= max_upstream_depth:
            continue
        cur_nid = _cell_nid(cur_sh, cur_r, cur_c)

        for ref in cur_rec.refs:
            if len(nodes) >= max_nodes:
                break
            if ref.ref_kind in ("internal_cell", "cross_sheet_cell") and ref.first is not None:
                pr, pc = ref.first
                p_key = (ref.source_sheet, pr, pc)
                p_nid = _cell_nid(ref.source_sheet, pr, pc)
                p_rec = intelligence.formula_records.get(p_key)
                if p_key == focus_key:
                    cycle_path = [f"{focus_sheet}!{focus_coord}", f"{cur_sh}!{_cell_coord(cur_r, cur_c)}", f"{focus_sheet}!{focus_coord}"]
                if p_nid not in nodes:
                    nodes[p_nid] = LineageNode(
                        node_id=p_nid,
                        sheet_name=ref.source_sheet,
                        coord_label=_cell_coord(pr, pc),
                        display_label=f"{ref.source_sheet}!{_cell_coord(pr, pc)}",
                        node_kind="formula_cell" if p_rec else "input_cell",
                        formula=p_rec.formula if p_rec else None,
                        cached_display=p_rec.cached_display if p_rec else "",
                        has_cached_value=p_rec.has_cached_value if p_rec else True,
                        depth=-(depth + 1),
                        resolution_status=ref.resolution_status,
                    )
                ek = (p_nid, cur_nid, ref.ref_kind)
                if ek not in edges_map:
                    edges_map[ek] = LineageEdge(p_nid, cur_nid, ref.ref_kind, ref.target_ref, ref.resolution_status)
                if p_key not in visited_up and p_rec is not None:
                    visited_up.add(p_key)
                    up_queue.append((ref.source_sheet, pr, pc, depth + 1))
            else:
                # Compact non-expanded node: range, named range, structured table, external, restricted, or unresolved
                if ref.ref_kind in ("internal_range", "cross_sheet_range"):
                    n_kind = "range"
                elif ref.ref_kind == "named_range":
                    n_kind = "named_range"
                elif ref.ref_kind == "structured_table":
                    n_kind = "structured_table"
                elif ref.ref_kind == "external_ref":
                    n_kind = "external"
                elif ref.ref_kind == "restricted_ref":
                    n_kind = "restricted"
                else:
                    n_kind = "unresolved"

                p_nid = f"{n_kind}:{ref.source_sheet}:{ref.target_ref}"
                if p_nid not in nodes:
                    disp = (
                        ref.target_ref if n_kind in ("external", "unresolved", "restricted")
                        else f"{ref.source_sheet}!{ref.target_ref}"
                    )
                    nodes[p_nid] = LineageNode(
                        node_id=p_nid,
                        sheet_name=ref.source_sheet,
                        coord_label=ref.target_ref,
                        display_label=disp,
                        node_kind=n_kind,
                        depth=-(depth + 1),
                        resolution_status=ref.resolution_status,
                    )
                ek = (p_nid, cur_nid, ref.ref_kind)
                if ek not in edges_map:
                    edges_map[ek] = LineageEdge(p_nid, cur_nid, ref.ref_kind, ref.target_ref, ref.resolution_status)

    # Bounded downstream traversal (Focus -> Dependents)
    direct_deps_list: list[tuple[str, str, str]] = []
    impacted_sheets_set: set[str] = set()
    extra_by_key: dict[tuple[str, int, int], FormulaRecord] = {}
    if extra_reverse_records:
        for er in extra_reverse_records:
            extra_by_key[(er.sheet_name, er.row, er.col)] = er

    visited_down: set[tuple[str, int, int]] = {focus_key}
    down_queue: deque[tuple[str, int, int, int]] = deque([(focus_sheet, focus_row, focus_col, 0)])

    while down_queue and len(nodes) < max_nodes:
        cur_sh, cur_r, cur_c, depth = down_queue.popleft()
        if depth >= max_downstream_depth:
            continue
        cur_nid = _cell_nid(cur_sh, cur_r, cur_c)
        dep_keys = _match_reverse_dependents(intelligence, cur_sh, cur_r, cur_c)
        if depth == 0 and extra_reverse_records:
            seen_d = set(dep_keys)
            for er in extra_reverse_records:
                k = (er.sheet_name, er.row, er.col)
                if k not in seen_d:
                    dep_keys.append(k)
                    seen_d.add(k)

        for d_sh, d_r, d_c in dep_keys:
            if len(nodes) >= max_nodes:
                break
            d_rec = intelligence.formula_records.get((d_sh, d_r, d_c)) or extra_by_key.get((d_sh, d_r, d_c))
            d_coord = _cell_coord(d_r, d_c)
            d_nid = _cell_nid(d_sh, d_r, d_c)
            impacted_sheets_set.add(d_sh)
            if depth == 0:
                direct_deps_list.append((d_sh, d_coord, d_rec.formula if d_rec else ""))

            if (d_sh, d_r, d_c) == focus_key and depth > 0:
                cycle_path = [f"{focus_sheet}!{focus_coord}", f"{cur_sh}!{_cell_coord(cur_r, cur_c)}", f"{focus_sheet}!{focus_coord}"]

            if d_nid not in nodes:
                nodes[d_nid] = LineageNode(
                    node_id=d_nid,
                    sheet_name=d_sh,
                    coord_label=d_coord,
                    display_label=f"{d_sh}!{d_coord}",
                    node_kind="formula_cell",
                    formula=d_rec.formula if d_rec else None,
                    cached_display=d_rec.cached_display if d_rec else "",
                    has_cached_value=d_rec.has_cached_value if d_rec else True,
                    depth=depth + 1,
                    resolution_status="resolved",
                )
            ek = (cur_nid, d_nid, "downstream_dep")
            if ek not in edges_map:
                edges_map[ek] = LineageEdge(cur_nid, d_nid, "downstream_dep", f"{cur_sh}!{_cell_coord(cur_r, cur_c)}", "resolved")

            if (d_sh, d_r, d_c) not in visited_down:
                visited_down.add((d_sh, d_r, d_c))
                down_queue.append((d_sh, d_r, d_c, depth + 1))

    is_complete = (
        intelligence.coverage_status == "exact"
        and not intelligence.formula_index_truncated
        and len(nodes) < max_nodes
    )
    if is_complete:
        cov_note = "Static index covers accessible sheets. Display depth is bounded, dynamic references may be unresolved."
    else:
        cov_note = (
            "Bounded static lineage within inspected cells/index; run 'What depends on this?' for a targeted reverse scan."
        )

    return LineageGraph(
        focus_sheet=focus_sheet,
        focus_coord=focus_coord,
        focus_formula=focus_rec.formula if focus_rec else None,
        nodes=tuple(nodes.values()),
        edges=tuple(edges_map.values()),
        direct_precedents=focus_rec.refs if focus_rec else (),
        direct_dependents=tuple(direct_deps_list[:100]),
        impacted_sheets=tuple(sorted(impacted_sheets_set)),
        is_complete_reverse=is_complete,
        coverage_note=cov_note,
        cell_cycle_detected=bool(cycle_path),
        cell_cycle_path=tuple(cycle_path),
    )


def find_dependency_paths(
    overview: WorkbookOverview,
    edges: list[DependencyEdge],
    source: str,
    target: str,
    *,
    max_hops: int = 6,
    max_paths: int = 5,
) -> GraphPathResult:
    """Find shortest and bounded alternative directed Precedent -> Dependent paths."""
    if not source or not target:
        return GraphPathResult(source=source, target=target, paths=(), shortest_hops=None)
    if source == target:
        return GraphPathResult(source=source, target=target, paths=((source,),), shortest_hops=0)

    internal_kinds = {"cross_sheet", "named_range", "structured_table", "object_relationship"}
    adj: dict[str, list[str]] = defaultdict(list)
    for e in edges:
        if e.edge_kind in internal_kinds and e.source_sheet != e.target_sheet:
            if e.target_sheet not in adj[e.source_sheet]:
                adj[e.source_sheet].append(e.target_sheet)
    for k in adj:
        adj[k].sort()

    found: list[tuple[str, ...]] = []
    queue: deque[tuple[str, ...]] = deque([(source,)])
    while queue and len(found) < max_paths:
        path = queue.popleft()
        if len(path) - 1 >= max_hops:
            continue
        cur = path[-1]
        for nxt in adj.get(cur, ()):
            if nxt in path:
                continue
            nxt_path = path + (nxt,)
            if nxt == target:
                found.append(nxt_path)
                if len(found) >= max_paths:
                    break
            else:
                queue.append(nxt_path)

    partial_sheets = [s.name for s in overview.sheets if not s.accessible or s.coverage in ("leading_region", "partial", "metadata")]
    warn = (
        f"Incomplete/restricted coverage on {len(partial_sheets)} sheet(s): absence of a path does not guarantee no dependency exists."
        if partial_sheets
        else ""
    )
    shortest = (len(found[0]) - 1) if found else None
    return GraphPathResult(
        source=source,
        target=target,
        paths=tuple(found),
        shortest_hops=shortest,
        coverage_warning=warn,
    )


def compute_reachability(
    edges: list[DependencyEdge],
    node: str,
    *,
    max_depth: int = 4,
) -> tuple[dict[str, int], dict[str, int]]:
    """Return (upstream_precedents_with_hops, downstream_dependents_with_hops) for node."""
    internal_kinds = {"cross_sheet", "named_range", "structured_table", "object_relationship"}
    fwd: dict[str, set[str]] = defaultdict(set)
    rev: dict[str, set[str]] = defaultdict(set)
    for e in edges:
        if e.edge_kind in internal_kinds and e.source_sheet != e.target_sheet:
            fwd[e.source_sheet].add(e.target_sheet)
            rev[e.target_sheet].add(e.source_sheet)

    def _bfs(adj: dict[str, set[str]]) -> dict[str, int]:
        dist: dict[str, int] = {}
        dq: deque[tuple[str, int]] = deque([(node, 0)])
        while dq:
            cur, d = dq.popleft()
            if d >= max_depth:
                continue
            for nxt in sorted(adj.get(cur, ())):
                if nxt != node and nxt not in dist:
                    dist[nxt] = d + 1
                    dq.append((nxt, d + 1))
        return dist

    return _bfs(rev), _bfs(fwd)


def compute_bottlenecks(
    overview: WorkbookOverview,
    edges: list[DependencyEdge],
) -> list[GraphBottleneckItem]:
    """Compute unweighted Brandes betweenness centrality + flow on internal sheet graph."""
    internal_kinds = {"cross_sheet", "named_range", "structured_table"}
    vertices = [s.name for s in overview.sheets if s.accessible]
    if len(vertices) < 2:
        return []
    vset = set(vertices)
    adj: dict[str, list[str]] = {v: [] for v in vertices}
    in_deg = dict.fromkeys(vertices, 0)
    out_deg = dict.fromkeys(vertices, 0)
    w_flow = dict.fromkeys(vertices, 0)
    seen_pairs: set[tuple[str, str]] = set()

    for e in edges:
        if e.edge_kind not in internal_kinds:
            continue
        if e.source_sheet not in vset or e.target_sheet not in vset or e.source_sheet == e.target_sheet:
            continue
        w_flow[e.source_sheet] += e.ref_count
        w_flow[e.target_sheet] += e.ref_count
        pair = (e.source_sheet, e.target_sheet)
        if pair not in seen_pairs:
            seen_pairs.add(pair)
            adj[e.source_sheet].append(e.target_sheet)
            out_deg[e.source_sheet] += 1
            in_deg[e.target_sheet] += 1

    cb: dict[str, float] = dict.fromkeys(vertices, 0.0)
    for s in vertices:
        stack: list[str] = []
        pred: dict[str, list[str]] = {w: [] for w in vertices}
        sigma: dict[str, int] = dict.fromkeys(vertices, 0)
        sigma[s] = 1
        dist: dict[str, int] = dict.fromkeys(vertices, -1)
        dist[s] = 0
        q_bfs: deque[str] = deque([s])
        while q_bfs:
            v = q_bfs.popleft()
            stack.append(v)
            for w in adj[v]:
                if dist[w] < 0:
                    q_bfs.append(w)
                    dist[w] = dist[v] + 1
                if dist[w] == dist[v] + 1:
                    sigma[w] += sigma[v]
                    pred[w].append(v)
        delta: dict[str, float] = dict.fromkeys(vertices, 0.0)
        while stack:
            w = stack.pop()
            for v in pred[w]:
                if sigma[w] > 0:
                    delta[v] += (sigma[v] / sigma[w]) * (1.0 + delta[w])
            if w != s:
                cb[w] += delta[w]

    items = [
        GraphBottleneckItem(
            sheet_name=v,
            betweenness=round(cb[v], 2),
            in_degree=in_deg[v],
            out_degree=out_deg[v],
            weighted_flow=w_flow[v],
        )
        for v in vertices
        if cb[v] > 0 or (in_deg[v] > 0 and out_deg[v] > 0)
    ]
    items.sort(key=lambda it: (-it.betweenness, -(it.in_degree * it.out_degree), -it.weighted_flow, it.sheet_name))
    return items[:15]


def _find_region_for_cell(sheet: SheetSummary | None, row: int, col: int) -> str:
    if sheet is None:
        return "Sheet"
    for reg in sheet.regions:
        if reg.first_row <= row <= reg.last_row and reg.first_col <= col <= reg.last_col:
            return reg.name
    return f"{sheet.name} (Unassigned)"


def build_region_dependency_edges(
    overview: WorkbookOverview,
    formula_records: dict[tuple[str, int, int], FormulaRecord],
) -> list[RegionDependencyEdge]:
    """Derive Precedent -> Dependent region-level edges from indexed formula records."""
    by_name = {s.name: s for s in overview.sheets if s.accessible}
    counts: dict[tuple[str, str, str, str, str], int] = defaultdict(int)
    samples: dict[tuple[str, str, str, str, str], list[str]] = defaultdict(list)

    for rec in formula_records.values():
        tgt_sh = by_name.get(rec.sheet_name)
        tgt_reg = _find_region_for_cell(tgt_sh, rec.row, rec.col)
        for ref in rec.refs:
            if ref.resolution_status != "resolved" or ref.first is None:
                continue
            src_sh = by_name.get(ref.source_sheet)
            src_reg = _find_region_for_cell(src_sh, ref.first[0], ref.first[1])
            if src_sh and tgt_sh and src_sh.name == tgt_sh.name and src_reg == tgt_reg:
                continue
            key = (ref.source_sheet, src_reg, rec.sheet_name, tgt_reg, ref.ref_kind)
            counts[key] += 1
            if len(samples[key]) < 4:
                samples[key].append(f"{rec.sheet_name}!{rec.coord} <- {ref.source_sheet}!{ref.target_ref}")

    out = [
        RegionDependencyEdge(
            source_sheet=src_s,
            source_region=src_r,
            target_sheet=tgt_s,
            target_region=tgt_r,
            ref_count=cnt,
            edge_kind=kind,
            sample_refs=tuple(samples[(src_s, src_r, tgt_s, tgt_r, kind)]),
        )
        for (src_s, src_r, tgt_s, tgt_r, kind), cnt in sorted(counts.items(), key=lambda x: -x[1])
    ]
    return out[:120]


def build_object_dependency_edges(
    overview: WorkbookOverview,
    objects: list[WorkbookObjectItem],
    pivots: list[PivotDetail],
) -> list[DependencyEdge]:
    """Build object-level Precedent -> Dependent relationships (distinct from formula dependencies)."""
    acc_names = {s.name.casefold(): s.name for s in overview.sheets if s.accessible}
    edges: list[DependencyEdge] = []

    for pv in pivots:
        if pv.source_sheet and pv.source_sheet != pv.sheet_name and pv.status != "restricted":
            edges.append(
                DependencyEdge(
                    source_sheet=pv.source_sheet,
                    target_sheet=pv.sheet_name,
                    ref_count=max(1, len(pv.value_fields)),
                    edge_kind="object_relationship",
                    sample_refs=(f"Pivot '{pv.name}' @ {pv.location_ref} <- {pv.source_sheet}!{pv.source_ref or pv.source_table or ''}",),
                    resolution_status="resolved" if pv.status == "parsed" else "partial",
                    coverage="metadata",
                )
            )

    for obj in objects:
        if obj.category != "chart":
            continue
        for up_sh in obj.metadata.get("upstream_sheets", ()):
            canon = acc_names.get(str(up_sh).casefold())
            if canon and canon != obj.sheet_name:
                edges.append(
                    DependencyEdge(
                        source_sheet=canon,
                        target_sheet=obj.sheet_name,
                        ref_count=max(1, len(obj.upstream_refs)),
                        edge_kind="object_relationship",
                        sample_refs=(f"Chart '{obj.name}' <- {obj.upstream_refs[0] if obj.upstream_refs else canon}",),
                        resolution_status="resolved",
                        coverage="metadata",
                    )
                )
    return edges


def render_graph_to_svg(
    nodes: list[tuple[str, float, float, float, float, str, str]],
    edges: list[tuple[float, float, float, float, str, str]],
    *,
    title: str = "ExcelLens Dependency Graph",
    theme: str = "light",
    width: int = 1280,
    height: int = 760,
) -> str:
    """Export a pure-Python crisp SVG rendering of nodes (label, x, y, w, h, bg, fg) and edges."""
    dark = theme == "dark"
    bg = "#11161D" if dark else "#F8FAFC"
    ink = "#E6EDF3" if dark else "#162230"

    if not nodes:
        return f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}"><rect width="{width}" height="{height}" fill="{bg}"/></svg>'

    min_x = min(n[1] for n in nodes) - 40
    min_y = min(n[2] for n in nodes) - 60
    max_x = max(n[1] + n[3] for n in nodes) + 40
    max_y = max(n[2] + n[4] for n in nodes) + 40
    vb_w = max(200.0, max_x - min_x)
    vb_h = max(200.0, max_y - min_y)

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="{min_x:.1f} {min_y:.1f} {vb_w:.1f} {vb_h:.1f}">',
        f'<rect x="{min_x:.1f}" y="{min_y:.1f}" width="{vb_w:.1f}" height="{vb_h:.1f}" fill="{bg}"/>',
        f'<text x="{min_x + 16:.1f}" y="{min_y + 28:.1f}" font-family="Segoe UI, sans-serif" font-size="16" font-weight="700" fill="{ink}">{html.escape(title)}</text>',
    ]
    for x1, y1, x2, y2, stroke, dash in edges:
        cx = (x1 + x2) / 2.0
        d_attr = ' stroke-dasharray="6,4"' if dash else ""
        parts.append(
            f'<path d="M {x1:.1f} {y1:.1f} C {cx:.1f} {y1:.1f}, {cx:.1f} {y2:.1f}, {x2:.1f} {y2:.1f}" '
            f'fill="none" stroke="{stroke}" stroke-width="1.8"{d_attr}/>'
        )
    for label, x, y, w, h, n_bg, n_fg in nodes:
        parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="8" fill="{n_bg}" stroke="{n_fg}" stroke-width="1.5"/>')
        parts.append(
            f'<text x="{x + 12:.1f}" y="{y + h / 2 + 4:.1f}" font-family="Segoe UI, sans-serif" font-size="12" font-weight="600" fill="{ink}">'
            f'{html.escape(label[:34])}</text>'
        )
    parts.append("</svg>")
    return "\n".join(parts)

