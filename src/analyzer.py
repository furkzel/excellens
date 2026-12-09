"""Coordinate restricted readers and reduce observations into public audit metrics."""
from contextlib import ExitStack, contextmanager, redirect_stdout, redirect_stderr
from collections import Counter
from decimal import localcontext
from io import BytesIO
import logging
from time import perf_counter
import re
import warnings

from .extractor import WorkbookReader, rectangle, integer, local, Strings, rich_text
from .formulas import FormulaAudit, UNRESOLVED, graph_stats, QUAL, unquote_sheet
from .models import AnalysisResult, Cell, Row
from .profiling import DistinctBudget, Region, candidate_table
from .security import AuditError, Package
from . import security
from .intelligence import Discovery, Study
from .optimizer import discover_relationships
from .vba_reader import extract_vba_modules

KPI = {
    "Actual": r"actual|actuals|gerçekleşen|gerceklesen|fiili",
    "Budget": r"budget|bütçe|butce|planlanan",
    "Variance": r"variance|sapma|fark",
    "Growth": r"growth|büyüme|buyume|artış|artis",
    "Ratio": r"ratio|oran|marj|margin",
}
KPI = {label: re.compile(r"(?<![^\W_])(?:" + words + r")(?![^\W_])", re.I)
       for label, words in KPI.items()}
COMPONENTS = (
    "worksheets", "chartsheets", "tables", "styles", "pivots", "pivot_caches", "pivot_records",
    "charts", "external_workbooks", "vba", "data_model", "power_query", "connection_parts",
    "query_tables", "shared_strings", "calculation_chain", "defined_names", "pivot_cache_refs",
    "external_refs",
)


class DiscardOutput:
    def write(self, value):
        return len(value)

    def flush(self):
        pass


@contextmanager
def quiet_optional_parser():
    """Optional analyzers can log snippets. The CLI runs this boundary serially."""
    previous = logging.root.manager.disable
    sink = DiscardOutput()
    try:
        logging.disable(logging.CRITICAL)
        with warnings.catch_warnings(), redirect_stdout(sink), redirect_stderr(sink):
            warnings.simplefilter("ignore")
            yield
    finally:
        logging.disable(previous)


def classify(formulas, alias, name, evidence):
    for label, pattern in KPI.items():
        if pattern.search(name):
            formulas.candidate(alias, label, evidence)


def inspect_formulas(audit, state):
    result = audit.result
    reason_count = sum(audit.unresolved.values())
    for label in ("formulas", "cached_formulas", "shared_formulas", "volatile_formulas",
                  "dynamic_formulas", "max_depth", "full_column", "full_row", "unresolved_formulas"):
        result.add("Formulas", "Workbook", label, audit.stats[label], state, audit.stats["formulas"])
    if audit.reader.policy.architecture:
        for label in ("resolved_named", "resolved_structured"):
            result.add("Formulas", "Workbook", label, audit.stats[label], state, audit.stats["formulas"])
    pattern_status = "partial" if "formula_pattern_budget" in result.partial or reason_count else state
    result.add("Formulas", "Workbook", "repeated_patterns",
               sum(count >= 2 for count in audit.patterns.values()), pattern_status, audit.stats["formulas"])
    func_status = "partial" if audit.unresolved["shared_anchor"] or audit.unresolved["formula_limit"] else state
    for key, n in sorted(audit.functions.items()):
        result.add("Formulas", "Workbook", "function_" + key, n, func_status, audit.stats["formulas"])
    for reason in UNRESOLVED:
        if audit.unresolved[reason]:
            result.add("Formulas", "Workbook", reason, audit.unresolved[reason], "unresolved",
                       audit.stats["formulas"])
    for section, vertices, edges, extra in (
        ("sheet_graph", audit.sheet_vertices, audit.sheet_edges, "sheet_graph_budget"),
        ("cell_graph", audit.vertices, audit.edges, "cell_graph_budget"),
    ):
        if not vertices:
            result.add("Dependencies", section, "vertices", 0, "not_available", 0)
            continue
        status = "partial" if reason_count or extra in result.partial or state == "partial" or (
            section == "cell_graph" and audit.stats["unexpanded_refs"]
        ) else "exact"
        outgoing, incoming, cycles, depth = graph_stats(vertices, edges)
        result.add("Dependencies", section, "vertices", len(vertices), status, len(vertices))
        result.add("Dependencies", section, "edges", len(edges), status, len(vertices))
        result.add("Dependencies", section, "cycle_components", len(cycles), status, len(vertices),
                   "static_cell_cycles" if section == "cell_graph" else "sheet_cycle_candidates")
        result.add("Dependencies", section, "longest_dag", depth, status if depth is not None else
                   "not_available", len(vertices), "edges_in_resolved_dag")
        if section == "sheet_graph":
            for sheet in sorted(vertices):
                result.add("Dependencies", sheet, "in_degree", len(incoming[sheet]), status, len(vertices))
                result.add("Dependencies", sheet, "out_degree", len(outgoing[sheet]), status, len(vertices))
            for left, right in sorted(edges):
                result.add("Dependencies", left, "source_to_dependent", right, status, 1)
        else:
            for label, graph in (("in_degree", incoming), ("out_degree", outgoing)):
                result.add("Dependencies", section, f"max_{label}", max(map(len, graph.values())),
                           status, len(vertices))
        for component in sorted(tuple(sorted(group)) for group in cycles)[:100]:
            names = [node if isinstance(node, str) else f"{node[0]}/R{node[1]}C{node[2]}"
                     for node in sorted(component)[:12]]
            if len(component) > 12:
                names.append("…")
            result.add("Dependencies", section, "cycle_members", " · ".join(names),
                       status, len(component))
        if len(cycles) > 100:
            result.partial.add("cycle_display_budget")
    if audit.stats["unexpanded_refs"]:
        result.add("Dependencies", "cell_graph", "unexpanded_refs", audit.stats["unexpanded_refs"],
                   "unresolved", audit.stats["formulas"])
    if reason_count:
        result.partial.add("formula_unresolved")


def audit_connections(reader):
    result = reader.result
    parts = reader.linked("connections", "connection_parts")
    if not parts:
        if reader.counts["connection_parts"]:
            result.partial.add("connection_unavailable")
        result.add("Connections", "Workbook", "connections", state="not_available",
                   note="connection_unavailable" if reader.counts["connection_parts"] else "absent")
        return
    try:
        with quiet_optional_parser():
            import sqlglot
            from sqlglot import exp
    except ImportError:
        sqlglot = None
    tags = {"dbPr": "database", "olapPr": "olap", "webPr": "web",
            "textPr": "text", "rangePr": "range"}
    ordinal = 0
    for part in parts:
        for _, element in reader.spreadsheet(part, "connections", retain=("connection",)):
            ordinal += 1
            if ordinal > reader.package.limits.patterns:
                result.partial.add("connection_budget")
                break
            alias = f"L{ordinal:03}"
            if any(local(key).casefold() in ("protected", "password", "credentials", "savepassword")
                   for key in element.attrib):
                result.add("Connections", alias, "connection", state="not_available", note="restricted")
                result.partial.add("connection_restricted")
                continue
            children = {local(child.tag): child for child in element
                        if child.tag.startswith(element.tag.split("}", 1)[0] + "}")}
            kinds = [kind for tag, kind in tags.items() if tag in children]
            result.add("Connections", alias, "connection_type", ", ".join(kinds) if kinds else "other", n=1)
            targets = reader.connection_targets.get(integer(element.get("id")), ())
            for target in targets:
                result.add("Connections", alias, "target_alias", target, n=1, note="table_connection_id")
            database = children.get("dbPr")
            command = database.get("command", "") if database is not None else ""
            result.add("Connections", alias, "stored_command", int(bool(command)), n=1)
            if not command or database.get("commandType") != "2":
                continue
            if sqlglot is None:
                outcome = "sql_dependency"
            elif len(command) > 4096 or not re.match(r"\s*(?:SELECT|WITH)\b", command, re.I):
                outcome = "sql_unsupported"
            else:
                try:
                    with quiet_optional_parser():
                        statements = sqlglot.parse(command, read="tsql")
                    if len(statements) != 1 or not isinstance(statements[0], exp.Query):
                        outcome = "sql_unsupported"
                    else:
                        tree = statements[0]
                        for label, node in (("sql_joins", exp.Join), ("sql_group_by", exp.Group),
                                            ("sql_aggregates", exp.AggFunc), ("sql_tables", exp.Table)):
                            result.add("Connections", alias, label, sum(1 for _ in tree.find_all(node)), n=1)
                        result.add("Connections", alias, "sql_statement", "static_query", n=1)
                        continue
                except (sqlglot.errors.SqlglotError, ValueError, RecursionError):
                    outcome = "sql_parse_failed"
            result.add("Connections", alias, "sql_summary", state="detected_not_parsed", note=outcome)
            result.partial.add(outcome)


def vba_static_targets(source, visible):
    """Identify local declarations, call candidates and visible sheet literals."""
    declarations = re.compile(r"(?im)^[ \t]*(?:(?:Public|Private|Friend|Static)[ \t]+)*"
                              r"(?:Sub|Function|Property[ \t]+(?:Get|Let|Set))[ \t]+(\w+)")
    line_tokens = re.compile(r'"(?:[^"]|"")*"|\'[^\r\n]*|(?im:^\s*Rem\b[^\r\n]*)')
    uncommented = line_tokens.sub(lambda match: match[0] if match[0].startswith('"') else "", source)
    safe_code = re.sub(r'"(?:[^"]|"")*"', '""', uncommented)
    names = {match[1].casefold() for match in declarations.finditer(safe_code)}
    local_calls = sum(name.casefold() in names for name in re.findall(r"(?i)\bCall\s+(\w+)", safe_code))
    matches = re.findall(r'(?i)\b(?:Worksheets|Sheets)\s*\(\s*"((?:[^"]|"")*)"\s*\)', uncommented)
    sheets = {visible[key] for name in matches if (key := name.replace('""','"').casefold()) in visible}
    return len(list(declarations.finditer(safe_code))), local_calls, sheets, safe_code


def audit_vba(reader):
    result = reader.result
    inventory = reader.counts["vba"]
    if not inventory:
        result.add("Macros", "Workbook", "vba", 0, n=0, note="absent")
        return
    parts = reader.linked("vbaProject", "vba")
    if len(parts) != 1 or inventory != 1:
        reason = "vba_unavailable"
    else:
        reason = "vba_unavailable"
        try:
            binary = reader.package.binary(parts[0])
            modules = extract_vba_modules(binary, reader.package.limits.optional_bytes)
            counts = Counter()
            size = 0
            visible = {sheet.name.casefold(): sheet.alias for sheet in reader.sheets if reader.accessible(sheet)}
            targets = set()
            for _, source in modules:
                size += len(source)
                counts["vba_modules"] += 1
                if size > reader.package.limits.optional_bytes or counts["vba_modules"] > 512:
                    raise AuditError("optional_limit", 3)
                procedures, calls, sheets, clean = vba_static_targets(source, visible)
                counts["vba_procedures"] += procedures
                counts["vba_static_calls"] += calls
                targets.update(sheets)
                for label, pattern in {
                    "vba_refresh": r"\bRefresh(?:All)?\b",
                    "vba_export": r"\b(?:ExportAsFixedFormat|SaveAs)\b",
                    "vba_write": r"\b(?:Write|Print)\s*#|\.Value2?\s*=",
                    "vba_call": r"\bCall\b|\.Run\b|\bShell\b",
                }.items():
                    counts[label] += bool(re.search(pattern, clean, re.I))
            if not counts["vba_modules"]:
                raise AuditError("vba_unavailable", 3)
            for label in ("vba_modules", "vba_procedures", "vba_static_calls", "vba_refresh", "vba_export",
                          "vba_write", "vba_call"):
                result.add("Macros", "Workbook", label, counts[label], "inferred",
                           counts["vba_modules"], "static_vba")
            for alias in sorted(targets):
                result.add("Macros", alias, "vba_target_sheet", state="candidate",
                           note="visible_literal_sheet_reference")
            return
        except AuditError as exc:
            if exc.status != 3:
                raise
            reason = exc.code
        except Exception:
            reason = "vba_parse_failed"
    result.add("Macros", "Workbook", "vba", inventory, "detected_not_parsed", inventory, reason)
    result.partial.add(reason)


def audit_sheets(reader, formulas, study=None, bound_overrides=None):
    result = reader.result
    for sheet in reader.sheets:
        result.add("Structure", sheet.alias, "visibility", sheet.visibility, n=1)
        if reader.workbook_protected or sheet.protected:
            result.add("Structure", sheet.alias, "worksheet_scan", state="not_available", note="restricted")
        if not reader.accessible(sheet):
            if not reader.workbook_protected and not sheet.protected:
                result.add("Structure", sheet.alias, "worksheet_scan", state="not_available",
                           note="restricted" if sheet.visibility != "visible" else "worksheet_unavailable")
            if sheet.visibility not in ("hidden", "veryHidden") and sheet.kind != "chartsheet":
                result.partial.add("worksheet_unavailable")
            continue
        tables = reader.tables(sheet)
        s_overrides = (bound_overrides or {}).get(sheet.alias, ())
        discovery = Discovery(reader, sheet, tables, study, manual_overrides=s_overrides) if study else None
        if not (reader.policy.restricted_cells and (sheet.hidden_rows or sheet.hidden_columns)):
            result.describe(sheet.alias, sheet.name)
        budget = DistinctBudget(reader.package.limits.distinct * 4)
        columns_left = reader.package.limits.columns * 2
        regions = []
        for index, table in enumerate(tables, 1):
            scope = f"{sheet.alias}/T{index:03}"
            width = table.last_col-table.first_col+1
            result.add("Structure", scope, "region_columns", width, n=1)
            result.add("Structure", scope, "region_rows", table.last_row-table.first_row+1, n=1,
                       note="table_extent")
            if table.connection is not None:
                reader.connection_targets.setdefault(table.connection, []).append(scope)
            for c, name in enumerate(table.labels, 1):
                if not study and not (reader.policy.restricted_cells and (sheet.hidden_rows or sheet.hidden_columns)):
                    classify(formulas, f"{scope}/C{c:03}", name, "table_header")
                    result.describe(f"{scope}/C{c:03}", name)
            if not discovery and not (reader.policy.restricted_cells and (sheet.hidden_rows or sheet.hidden_columns)):
                result.describe(scope, table.name)
            if reader.policy.values and not discovery and not (sheet.hidden_rows or sheet.hidden_columns):
                amount = min(columns_left, width, reader.package.limits.columns)
                regions.append(Region(table, reader.package.limits, budget, index, column_count=amount))
                columns_left -= amount
        formulas.begin_sheet()
        layout = Counter()
        first_row, first_col, last_row, last_col = None, None, None, None
        local_rows = local_cells = 0
        for row in reader.rows(sheet, layout):
            if discovery:
                discovery.observe(row)
            if row.restricted:
                continue
            local_rows += 1
            local_cells += len(row.cells)
            if row.cells:
                first_row = first_row or row.number
                last_row = row.number
                low, high = row.cells[0].col, row.cells[-1].col
                first_col = low if first_col is None else min(first_col, low)
                last_col = high if last_col is None else max(last_col, high)
            for cell in row.cells:
                formulas.observe(sheet, cell)
                if cell.kind in ("unknown", "unsupported", "unavailable", "date_fictitious", "date_serial"):
                    layout["uninterpreted_cells"] += 1
            if reader.policy.values and not discovery and not tables and not regions and local_rows <= 32:
                if candidate := candidate_table(row):
                    regions.append(Region(candidate, reader.package.limits, budget, 1, candidate=True))
                    for c, name in enumerate(candidate.labels[:reader.package.limits.columns], 1):
                        classify(formulas, f"{sheet.alias}/T001/C{c:03}", name, "density_header")
            for region in regions:
                region.observe(row)
        if discovery:
            discovery.finish()
        state = "partial" if reader.read_limit else "exact"
        if sheet.hidden_rows or sheet.hidden_columns:
            result.add("Structure", sheet.alias, "restricted_cells", state="not_available", note="restricted")
            result.partial.add("hidden_cells_skipped")
        result.add("Structure", sheet.alias, "scanned_rows", local_rows, state, local_rows)
        result.add("Structure", sheet.alias, "scanned_cells", local_cells, state, local_cells)
        if first_row is not None:
            result.add("Structure", sheet.alias, "observed_extent",
                       f"R{first_row}C{first_col} – R{last_row}C{last_col}", state, local_cells)
        dim = rectangle(sheet.dimension)
        if dim:
            result.add("Structure", sheet.alias, "declared_extent",
                       f"R{dim[0]}C{dim[1]} – R{dim[2]}C{dim[3]}", "declared", 1)
        elif sheet.dimension:
            result.add("Structure", sheet.alias, "declared_extent", state="unresolved", n=1)
        for key in ("mergeCell", "conditionalFormatting", "dataValidation", "drawing", "pivotTablePart",
                    "tablePart", "uninterpreted_cells"):
            result.add("Structure", sheet.alias, key, layout[key], state, local_rows)
        if layout["uninterpreted_cells"]:
            result.partial.add("unknown_cell_types")
        if reader.policy.values and not regions and not discovery:
            result.add("Data Profile", sheet.alias, "region_rows", state="not_available", note="no_region")
        for region in regions:
            region.report(result, sheet.alias, reader.read_limit)


def audit_names(reader, formulas):
    if not reader.defined:
        return
    for index, (name, scope, target) in enumerate(reader.defined, 1):
        resolved = QUAL.match(target.lstrip("="))
        if not resolved or not rectangle(target.lstrip("=")[resolved.end():]):
            continue
        sheet = formulas.sheets.get(unquote_sheet(resolved[1]).casefold())
        if sheet is None or not reader.accessible(sheet):
            continue
        if scope is not None:
            idx = integer(scope, 0, len(reader.sheets)-1)
            if idx is None or not reader.accessible(reader.sheets[idx]):
                continue
        classify(formulas, f"{sheet.alias}/N{index:03}", name, "defined_name")


def add_findings(result, formulas):
    if formulas.reader.policy.architecture:
        for identity, vertices, edges in (("F05", formulas.sheet_vertices, formulas.sheet_edges),
                                          ("F06", formulas.vertices, formulas.edges)):
            _, _, cycles, _ = graph_stats(vertices, edges)
            if cycles:
                result.add("Findings", "Workbook", identity + " static_dependency_cycle",
                           len(cycles), "candidate", len(vertices),
                           "high_priority; substantive_architecture; SCC; inspect dependency aliases")
    rules = (
        ("F01", "volatile_formulas", "Workbook", formulas.stats["volatile_formulas"], "medium_priority; review_recalculation"),
        ("F02", "unresolved_formulas", "Workbook", formulas.stats["unresolved_formulas"], "medium_priority; review_dependencies"),
        ("F03", "full_column", "Workbook", formulas.stats["full_column"], "low_priority; review_full_columns"),
        ("F04", "full_row", "Workbook", formulas.stats["full_row"], "low_priority; review_full_columns"),
    )
    for fid, label, scope, value, recommendation in rules:
        if value:
            result.add("Findings", scope, fid + " " + label, value, "inferred", value, recommendation)


def link_kpis(result, formulas):
    if not result.regions:
        return
    region_index = {}
    for region in result.regions:
        if region.resolved:
            region_index.setdefault(region.sheet, []).append(region)
    grouped = {}
    headers = {(m.scope, m.label): m for m in result.rows["KPI Candidates"]}
    for sheet, row, col, upstream, operation, unresolved in formulas.lineage:
        if operation is None or unresolved:
            continue
        region = next((item for item in region_index.get(sheet, ())
                       if item.first <= row <= item.last and item.left <= col <= item.right), None)
        source = f"{region.alias}/C{col-region.left+1:03}" if region else f"{sheet}/R{row}C{col}"
        kind = "Variance" if operation == "difference" else "Ratio"
        entry = grouped.setdefault((source, kind), {"refs": set(), "upstream": set()})
        entry["refs"].add(f"{sheet}/R{row}C{col}")
        entry["upstream"].update(upstream)
        if len(grouped) >= 240:
            result.partial.add("kpi_budget")
            break
    for (source, kind), info in grouped.items():
        title = headers.pop((source, kind), None)
        if title is not None:
            result.rows["KPI Candidates"].remove(title)
            result.report_count -= 1
        sample_ref = sorted(info["refs"])[0]
        result.add("KPI Candidates", source, kind, len(info["refs"]), "candidate", len(info["refs"]),
                   f"{'title_and_' if title else ''}formula_structure at {sample_ref}; "
                   f"upstream {', '.join(sorted(info['upstream']))}; business_definition_missing; requires_human_confirmation")


_CLEAR_SHEET_RE = re.compile(rb"protection|hidden|<!", re.I)


def _xml_bytes_clearly_unrestricted(package, part_name: str, limits) -> tuple[bool, list[str]]:
    """Fail-closed byte precheck before inline sharedStrings streaming on huge sheets; also extracts table r:ids."""
    table_ids: list[str] = []
    tail = b""
    with package.open(part_name) as raw_s:
        first_chunk = raw_s.read(65536)
        if not first_chunk:
            return False, []
        if first_chunk.startswith((b"\xff\xfe", b"\xfe\xff", b"\x00\x00")) or b"\x00" in first_chunk[:256]:
            return False, []
        overlap = b""
        chunk = first_chunk
        while chunk:
            buf = overlap + chunk
            if _CLEAR_SHEET_RE.search(buf):
                return False, []
            overlap = buf[-32:]
            tail = (tail + chunk)[-65536:]
            chunk = raw_s.read(1048576)
    if b"tableParts" in tail or b"tablepart" in tail.lower():
        matches = re.findall(rb'<[^>]*\btablePart\b[^>]*?:id="([^"]+)"', tail)
        for m in matches:
            rid = m.decode("utf-8", errors="ignore")
            if rid and len(rid) <= 128 and rid not in table_ids and len(table_ids) < limits.regions:
                table_ids.append(rid)
    return True, table_ids


def _emit_sheet_header_and_tables(reader, sheet, tables, result, formulas, discovery, regions, budget, columns_left):
    if not (reader.policy.restricted_cells and (sheet.hidden_rows or sheet.hidden_columns)):
        result.describe(sheet.alias, sheet.name)
    for index, table in enumerate(tables, 1):
        scope = f"{sheet.alias}/T{index:03}"
        width = table.last_col - table.first_col + 1
        result.add("Structure", scope, "region_columns", width, n=1)
        result.add("Structure", scope, "region_rows", table.last_row - table.first_row + 1, n=1,
                   note="table_extent")
        if table.connection is not None:
            reader.connection_targets.setdefault(table.connection, []).append(scope)
        for c, name in enumerate(table.labels, 1):
            if discovery is None and not (reader.policy.restricted_cells and (sheet.hidden_rows or sheet.hidden_columns)):
                classify(formulas, f"{scope}/C{c:03}", name, "table_header")
                result.describe(f"{scope}/C{c:03}", name)
        if discovery is None and not (reader.policy.restricted_cells and (sheet.hidden_rows or sheet.hidden_columns)):
            result.describe(scope, table.name)
        if reader.policy.values and discovery is None and not (reader.policy.restricted_cells and (sheet.hidden_rows or sheet.hidden_columns)):
            amount = min(columns_left, width, reader.package.limits.columns)
            regions.append(Region(table, reader.package.limits, budget, index, column_count=amount))
            columns_left -= amount
    return columns_left


def _emit_sheet_footer(reader, sheet, result, study, discovery, regions, layout,
                       local_rows, local_cells, first_row, last_row, first_col, last_col):
    state = "partial" if reader.read_limit else "exact"
    if sheet.hidden_rows or sheet.hidden_columns:
        result.add("Structure", sheet.alias, "restricted_cells", state="not_available", note="restricted")
        result.partial.add("hidden_cells_skipped")
    result.add("Structure", sheet.alias, "scanned_rows", local_rows, state, local_rows)
    result.add("Structure", sheet.alias, "scanned_cells", local_cells, state, local_cells)
    if first_row is not None:
        result.add("Structure", sheet.alias, "observed_extent",
                   f"R{first_row}C{first_col} \u2013 R{last_row}C{last_col}", state, local_cells)
    dim = rectangle(sheet.dimension)
    if dim:
        result.add("Structure", sheet.alias, "declared_extent",
                   f"R{dim[0]}C{dim[1]} \u2013 R{dim[2]}C{dim[3]}", "declared", 1)
    elif sheet.dimension:
        result.add("Structure", sheet.alias, "declared_extent", state="unresolved", n=1)
    for key in ("mergeCell", "conditionalFormatting", "dataValidation", "drawing", "pivotTablePart",
                "tablePart", "uninterpreted_cells"):
        result.add("Structure", sheet.alias, key, layout[key], state, local_rows)
    if layout["uninterpreted_cells"]:
        result.partial.add("unknown_cell_types")
    if reader.policy.values and not regions and discovery is None:
        result.add("Data Profile", sheet.alias, "region_rows", state="not_available", note="no_region")
    for region in regions:
        region.report(result, sheet.alias, reader.read_limit)


def _stage_resolved_region_batches(
    staging_session,
    resolved_regions,
    batches,
    cancellation,
) -> None:
    """Push resolved region rows from CanonicalBatch chunks into DuckDB staging without dense allocation."""
    from .v2.discovery_engine import canonical_stage_token

    if staging_session is None or not resolved_regions or not batches:
        return
    for reg in resolved_regions:
        if staging_session.memory_budget_exceeded:
            return
        width = reg.width
        first_r, last_r = reg.first, reg.last
        left_c, right_c = reg.left, reg.right
        excluded = getattr(reg, "excluded_rows", ())
        buf: dict[str, list[object]] = {"_source_row": []}
        for idx in range(1, width + 1):
            buf[f"C{idx:03}"] = []
        for b in batches:
            b_cols = b.cols
            b_kinds = b.kinds
            b_vals = b.values
            b_rvals = b.raw_values
            b_fids = b.format_ids
            b_compact = b.compact_mode
            b_fidx = b.formula_cells_idx
            b_forms = b.formulas
            b_has_arch = bool(b_fids)
            for idx_in_b, row_num in enumerate(b.row_numbers):
                if row_num < first_r or row_num > last_r or (excluded and row_num in excluded):
                    continue
                s_i, e_i = b.row_slices[idx_in_b]
                buf["_source_row"].append(row_num)
                row_vals: dict[int, str | None] = {}
                for c_pos in range(s_i, e_i):
                    col = b_cols[c_pos]
                    if left_c <= col <= right_c:
                        if b_compact:
                            has_f = c_pos in b_fidx
                        else:
                            has_f = bool(b_forms and b_forms[c_pos] is not None)
                        fid = b_fids[c_pos] if b_has_arch else None
                        row_vals[col] = canonical_stage_token(
                            b_kinds[c_pos], b_rvals[c_pos], b_vals[c_pos], fid, has_f
                        )
                for off in range(width):
                    buf[f"C{off + 1:03}"].append(row_vals.get(left_c + off))
                if len(buf["_source_row"]) >= 4096:
                    if not staging_session.append_region_rows(reg.alias, width, buf, cancellation):
                        return
                    for lst in buf.values():
                        lst.clear()
        if buf["_source_row"]:
            staging_session.append_region_rows(reg.alias, width, buf, cancellation)


def _audit_sheets_v2(reader, result, package, policy, stack, bound_overrides=None, staging_session=None):
    """Execute single-pass DefusedXML/expat sheet ingestion and dispatch Formulas/Discovery/Profiling."""
    from .v2.ingest import (
        IngestionCounters,
        resolve_batch_shared_strings,
        scan_worksheet_single_pass,
    )

    counters = IngestionCounters()
    cancellation = getattr(policy, "cancellation", None)
    stage_hook = getattr(policy, "stage_hook", None)
    has_sst = bool(reader.linked("sharedStrings", "shared_strings"))
    any_hidden_in_book = any(
        s.visibility != "visible" or s.kind not in ("worksheet", "chartsheet")
        for s in reader.sheets
    )
    visible_ws = [
        s for s in reader.sheets
        if s.visibility == "visible" and s.kind == "worksheet" and not s.protected
    ]
    total_ws_bytes = sum(
        package.members[s.part].file_size for s in visible_ws if s.part in package.members
    )
    stream_inline = False
    precheck_tables: dict[str, list[str]] = {}
    if policy.values and not any_hidden_in_book and total_ws_bytes > 8 * 1024 * 1024:
        # Always run _xml_bytes_clearly_unrestricted before inline streaming because
        # OOXML <sheetProtection> appears after </sheetData> in worksheet XML.
        all_clean = True
        for s in visible_ws:
            clean, t_ids = _xml_bytes_clearly_unrestricted(package, s.part, package.limits)
            if not clean:
                all_clean = False
                break
            precheck_tables[s.alias] = t_ids
        stream_inline = all_clean

    source_hash = getattr(staging_session, "source_sha256", "") if staging_session is not None else ""
    cache_canon = bool(staging_session is not None and getattr(staging_session, "allow_canonical_cache", False))
    stage_rel = bool(
        staging_session is not None
        and policy.mode == "architecture"
        and package.limits.relation_rows >= 512
    )
    scan_outputs = {}
    if stream_inline:
        from decimal import Decimal
        from .extractor import decode_date_serial
        from .intelligence import FORMULA_OR_UNKNOWN, observe_type
        from .v2.polars_engine import PolarsEngine

        if stage_hook:
            stage_hook("ingest_stream")
        for s in visible_ws:
            if s.alias in precheck_tables and precheck_tables[s.alias]:
                s.table_ids = list(precheck_tables[s.alias])
        if has_sst:
            reader.load_strings()
        formulas = FormulaAudit(reader)
        study = Study(reader) if policy.architecture else None
        uninterpreted_kinds = {"unknown", "unsupported", "unavailable", "date_fictitious", "date_serial"}
        num_kinds = {"number", "percent"}

        for sheet in reader.sheets:
            if cancellation is not None:
                cancellation.check()
            result.add("Structure", sheet.alias, "visibility", sheet.visibility, n=1)
            if reader.workbook_protected or sheet.protected:
                result.add("Structure", sheet.alias, "worksheet_scan", state="not_available", note="restricted")
            if not reader.accessible(sheet):
                if not reader.workbook_protected and not sheet.protected:
                    result.add("Structure", sheet.alias, "worksheet_scan", state="not_available",
                               note="restricted" if sheet.visibility != "visible" else "worksheet_unavailable")
                if sheet.visibility not in ("hidden", "veryHidden") and sheet.kind != "chartsheet":
                    result.partial.add("worksheet_unavailable")
                continue

            if reader.read_limit:
                discovery = Discovery(reader, sheet, [], study) if study else None
                result.describe(sheet.alias, sheet.name)
                if discovery:
                    discovery.finish()
                _emit_sheet_footer(reader, sheet, result, study, discovery, [], Counter(), 0, 0, None, None, None, None)
                continue

            tables = reader.tables(sheet)
            s_overrides = (bound_overrides or {}).get(sheet.alias, ())
            discovery = Discovery(reader, sheet, tables, study, manual_overrides=s_overrides) if study else None
            budget = DistinctBudget(reader.package.limits.distinct * 4)
            columns_left = reader.package.limits.columns * 2
            regions = []
            columns_left = _emit_sheet_header_and_tables(
                reader, sheet, tables, result, formulas, discovery, regions, budget, columns_left
            )
            formulas.begin_sheet()
            local_rows = 0
            local_cells = 0
            uninterpreted = 0
            first_row = last_row = first_col = last_col = None
            want_arch = policy.architecture
            date1904_flag = reader.date1904
            col_seen_cache: dict[tuple[int, int], set] = {}

            def _fallback_row_from_batch(b, idx_in_b, row_num):
                nonlocal local_rows, local_cells, uninterpreted, first_row, last_row, first_col, last_col
                start_i, end_i = b.row_slices[idx_in_b]
                b_cols = b.cols
                b_kinds = b.kinds
                b_vals = b.values
                b_rtypes = b.raw_types
                b_rvals = b.raw_values
                b_styles = b.styles
                b_fids = b.format_ids
                b_fcodes = b.format_codes
                b_forms = b.formulas
                b_fkinds = b.formula_kinds
                b_sis = b.shared_indices
                b_franges = b.formula_ranges
                b_cflags = b.cached_flags
                b_fopts = b.formula_options
                b_compact = b.compact_mode
                b_fidx = b.formula_cells_idx
                b_no_formulas = b_compact and not b_fidx
                b_has_arch_cols = bool(b_fids)
                cells_tup = []
                for i in range(start_i, end_i):
                    k = b_kinds[i]
                    v = b_vals[i]
                    rv = b_rvals[i]
                    if v is None and rv is not None and k in ("number", "percent", "currency"):
                        v = Decimal(rv)
                    elif v is None and rv is not None and k == "date" and b_rtypes[i] == "n":
                        _, v = decode_date_serial(date1904_flag, Decimal(rv))
                    if b_no_formulas:
                        ft = fk = fsi = fr = None
                        fc_flag = False
                        fo = ()
                    elif b_compact:
                        ft, fk, fsi, fr, fc_flag, fo = b_fidx.get(i, (None, None, None, None, False, ()))
                    else:
                        ft = b_forms[i]
                        fk = b_fkinds[i]
                        fsi = b_sis[i]
                        fr = b_franges[i]
                        fc_flag = b_cflags[i]
                        fo = b_fopts[i]
                    cells_tup.append(Cell(
                        row_num, b_cols[i], k, v,
                        rv if b_rtypes[i] == "n" else None,
                        ft, fk, fsi, fr, fc_flag,
                        b_rtypes[i] if want_arch else None,
                        rv if want_arch else None,
                        b_styles[i] if want_arch else None,
                        b_fids[i] if b_has_arch_cols else None,
                        b_fcodes[i] if b_has_arch_cols else None,
                        fo,
                    ))
                row = Row(sheet.alias, row_num, tuple(cells_tup))
                if discovery is not None:
                    discovery.observe(row)
                local_rows += 1
                local_cells += len(row.cells)
                if row.cells:
                    first_row = first_row or row.number
                    last_row = row.number
                    low, high = row.cells[0].col, row.cells[-1].col
                    first_col = low if first_col is None else min(first_col, low)
                    last_col = high if last_col is None else max(last_col, high)
                    for cell in row.cells:
                        if cell.kind in uninterpreted_kinds:
                            uninterpreted += 1
                if discovery is None and not tables and not regions and local_rows <= 32:
                    if candidate := candidate_table(row):
                        regions.append(Region(candidate, reader.package.limits, budget, 1, candidate=True))
                        for c, name in enumerate(candidate.labels[:reader.package.limits.columns], 1):
                            classify(formulas, f"{sheet.alias}/T001/C{c:03}", name, "density_header")
                for region in regions:
                    region.observe(row)

            def _on_batch(b):
                nonlocal local_rows, local_cells, uninterpreted, first_row, last_row, first_col, last_col
                row_nums = b.row_numbers
                if not row_nums:
                    return

                # Check eligibility for zero-dataclass vectorized columnar batch processing
                fast_prof_region = None
                disc_region = None
                if discovery is None:
                    if len(regions) == 1:
                        cand_r = regions[0]
                        if (
                            not cand_r.candidate
                            and cand_r.signatures is None
                            and row_nums[0] >= cand_r.first
                            and row_nums[-1] <= cand_r.last
                        ):
                            fast_prof_region = cand_r
                elif (
                    len(discovery.explicit) == 1
                    and not discovery.active
                    and not discovery.merge_heads
                ):
                    dr = discovery.explicit[0]
                    pr = dr.profile
                    if (
                        pr is not None
                        and pr.signatures is None
                        and row_nums[0] >= dr.first
                        and row_nums[-1] <= dr.last
                    ):
                        fast_prof_region = pr
                        disc_region = dr

                if fast_prof_region is not None:
                    f_col = fast_prof_region.table.first_col
                    l_col = fast_prof_region.table.last_col
                    b_cols = b.cols
                    # Confirm every cell lies strictly within [f_col, l_col]
                    in_bounds = True
                    min_c = b_cols[0]
                    max_c = min_c
                    for start_i, end_i in b.row_slices:
                        if start_i < end_i:
                            c0 = b_cols[start_i]
                            c1 = b_cols[end_i - 1]
                            if c0 < f_col or c1 > l_col:
                                in_bounds = False
                                break
                            if c0 < min_c:
                                min_c = c0
                            if c1 > max_c:
                                max_c = c1
                    if in_bounds:
                        from .profiling import UNKNOWN, fingerprint

                        prof_cols = fast_prof_region.columns
                        n_pcols = len(prof_cols)
                        raw_nums = [[] for _ in range(n_pcols)]
                        col_kinds = [col_obj.kinds for col_obj in prof_cols]
                        track_dist = [
                            (col_obj.distinct is not None and not col_obj.identifier)
                            for col_obj in prof_cols
                        ]
                        any_dist = any(track_dist)
                        dist_caches = []
                        if any_dist:
                            rid = id(fast_prof_region)
                            for ci in range(n_pcols):
                                if track_dist[ci]:
                                    cache = col_seen_cache.get((rid, ci))
                                    if cache is None:
                                        cache = set()
                                        col_seen_cache[(rid, ci)] = cache
                                    dist_caches.append(cache)
                                else:
                                    dist_caches.append(None)

                        b_kinds = b.kinds
                        b_vals = b.values
                        b_rvals = b.raw_values
                        b_forms = b.formulas
                        b_rtypes = b.raw_types
                        b_styles = b.styles
                        b_fids = b.format_ids
                        b_fcodes = b.format_codes
                        b_fkinds = b.formula_kinds
                        b_sis = b.shared_indices
                        b_franges = b.formula_ranges
                        b_cflags = b.cached_flags
                        b_fopts = b.formula_options
                        b_compact = b.compact_mode
                        b_fidx = b.formula_cells_idx
                        b_no_formulas = b_compact and not b_fidx
                        b_has_arch_cols = bool(b_fids)
                        rel_limit_rows = reader.package.limits.relation_rows
                        rel_limit_cols = reader.package.limits.columns
                        rel_limit_bytes = reader.package.limits.relation_bytes

                        for idx_in_b, (start_i, end_i) in enumerate(b.row_slices):
                            row_len = end_i - start_i
                            local_cells += row_len
                            if disc_region is not None:
                                disc_region.body_cells += row_len
                                disc_region.observed += 1
                                slot = disc_region.observed - 1
                                if slot >= rel_limit_rows:
                                    slot = disc_region.random.randrange(disc_region.observed)
                                if (
                                    disc_region.width <= rel_limit_cols
                                    and slot < rel_limit_rows
                                    and slot <= len(disc_region.sample)
                                ):
                                    row_map = {}
                                    for c_pos in range(start_i, end_i):
                                        k = b_kinds[c_pos]
                                        v = b_vals[c_pos]
                                        rv = b_rvals[c_pos]
                                        if v is None and rv is not None and k in ("number", "percent", "currency"):
                                            v = Decimal(rv)
                                        elif v is None and rv is not None and k == "date" and b_rtypes[c_pos] == "n":
                                            _, v = decode_date_serial(date1904_flag, Decimal(rv))
                                        if b_no_formulas:
                                            ft = fk = fsi = fr = None
                                            fc_flag = False
                                            fo = ()
                                        elif b_compact:
                                            ft, fk, fsi, fr, fc_flag, fo = b_fidx.get(c_pos, (None, None, None, None, False, ()))
                                        else:
                                            ft = b_forms[c_pos]
                                            fk = b_fkinds[c_pos]
                                            fsi = b_sis[c_pos]
                                            fr = b_franges[c_pos]
                                            fc_flag = b_cflags[c_pos]
                                            fo = b_fopts[c_pos]
                                        row_map[b_cols[c_pos]] = Cell(
                                            row_nums[idx_in_b], b_cols[c_pos], k, v,
                                            rv if b_rtypes[c_pos] == "n" else None,
                                            ft, fk, fsi, fr, fc_flag,
                                            b_rtypes[c_pos], rv, b_styles[c_pos],
                                            b_fids[c_pos] if b_has_arch_cols else None,
                                            b_fcodes[c_pos] if b_has_arch_cols else None,
                                            fo,
                                        )
                                    values = tuple(
                                        observe_type(row_map.get(col_i))
                                        for col_i in range(disc_region.left, disc_region.right + 1)
                                    )
                                    cost = 48 + 112 * len(values) + sum(
                                        4 * len(val[-1]) for val in values if val and isinstance(val[-1], str)
                                    )
                                    old = 0
                                    if slot < len(disc_region.sample):
                                        prev_t = disc_region.sample[slot]
                                        old = 48 + 112 * len(prev_t) + sum(
                                            4 * len(val[-1]) for val in prev_t if val and isinstance(val[-1], str)
                                        )
                                    if study.sample_bytes + cost - old > rel_limit_bytes:
                                        disc_region.flags.add("relationship_memory_budget")
                                    else:
                                        study.sample_bytes += cost - old
                                        disc_region.sample_bytes += cost - old
                                        if slot == len(disc_region.sample):
                                            disc_region.sample.append(values)
                                        else:
                                            disc_region.sample[slot] = values

                            for c_pos in range(start_i, end_i):
                                k = b_kinds[c_pos]
                                if not b_no_formulas:
                                    has_cell_f = (c_pos in b_fidx) if b_compact else (b_forms[c_pos] is not None)
                                    if has_cell_f and disc_region is not None:
                                        disc_region.formula_count += 1
                                if k in uninterpreted_kinds:
                                    uninterpreted += 1
                                    if disc_region is not None and k in FORMULA_OR_UNKNOWN:
                                        disc_region.flags.add("uninterpreted_value")
                                if k == "blank":
                                    continue
                                if k == "text":
                                    tv = b_vals[c_pos]
                                    if tv is None or not tv or not tv.strip():
                                        continue
                                col_idx = b_cols[c_pos] - f_col
                                if col_idx < n_pcols:
                                    ck = col_kinds[col_idx]
                                    ck[k] = ck.get(k, 0) + 1
                                    if any_dist and track_dist[col_idx] and k not in UNKNOWN:
                                        col_obj = prof_cols[col_idx]
                                        if k == "identifier_format":
                                            pass
                                        else:
                                            key_raw = b_vals[c_pos] if k == "text" else b_rvals[c_pos]
                                            dc = dist_caches[col_idx]
                                            cache_key = (k, key_raw)
                                            if cache_key not in dc:
                                                dc.add(cache_key)
                                                val_for_fp = b_vals[c_pos]
                                                if val_for_fp is None and key_raw is not None:
                                                    if k in ("number", "percent", "currency"):
                                                        val_for_fp = Decimal(key_raw)
                                                    elif k == "date" and b_rtypes[c_pos] == "n":
                                                        _, val_for_fp = decode_date_serial(date1904_flag, Decimal(key_raw))
                                                tok = fingerprint(k, val_for_fp)
                                                if col_obj.budget.add(col_obj.distinct, tok, col_obj.limits.distinct) is None:
                                                    col_obj.distinct = None
                                                    track_dist[col_idx] = False
                                                    dc.clear()
                                    if k in num_kinds:
                                        rv = b_rvals[c_pos]
                                        if rv is not None:
                                            raw_nums[col_idx].append(rv)

                        local_rows += len(row_nums)
                        if first_row is None:
                            first_row = row_nums[0]
                        last_row = row_nums[-1]
                        if b.cell_count:
                            first_col = min_c if first_col is None else min(first_col, min_c)
                            last_col = max_c if last_col is None else max(last_col, max_c)
                        fast_prof_region.last_seen = row_nums[-1]
                        if disc_region is not None:
                            discovery.previous = row_nums[-1]
                        for c_idx, col_obj in enumerate(prof_cols):
                            if raw_nums[c_idx]:
                                PolarsEngine.merge_numeric_column_chunk(col_obj, raw_nums[c_idx])
                        return

                # Fallback row-by-row processing (headers, distinct warmup, non-uniform bounds)
                for idx_in_b, row_num in enumerate(row_nums):
                    _fallback_row_from_batch(b, idx_in_b, row_num)

            def _on_batch_and_cache(b):
                _on_batch(b)
                if cache_canon and "cell_budget" not in result.partial:
                    staging_session.stage_canonical_batch(sheet.alias, b)
                if (
                    stage_rel
                    and discovery is not None
                    and len(discovery.explicit) == 1
                    and not discovery.active
                    and not staging_session.memory_budget_exceeded
                ):
                    dr = discovery.explicit[0]
                    if dr.resolved and "hidden_intersection" not in dr.flags:
                        if not dr.alias:
                            dr.alias = f"{sheet.alias}/T001"
                        _stage_resolved_region_batches(staging_session, [dr], [b], cancellation)

            out = scan_worksheet_single_pass(
                package, sheet, policy, result, counters,
                reader.styles, reader.formats, reader.date1904,
                source_sha256=source_hash, chunk_rows=2048,
                cancellation=cancellation, collect_batches=False,
                on_batch=_on_batch_and_cache if (cache_canon or stage_rel) else _on_batch,
                strings=reader.strings if has_sst else None,
                collect_formulas=True, skip_numeric_decimal=True, skip_date_decode=True,
                compact_batch=True,
            )
            if "cell_budget" in result.partial:
                reader.read_limit = True
            out.layout["uninterpreted_cells"] = uninterpreted
            reader.scanned_rows += local_rows
            reader.scanned_cells += local_cells
            if out.protected_aborted:
                result.add("Structure", sheet.alias, "worksheet_scan", state="not_available", note="restricted")
                continue
            for fcell in out.formula_cells:
                formulas.observe(sheet, fcell)
            scan_outputs[sheet.alias] = out
            if discovery:
                discovery.finish()
            _emit_sheet_footer(
                reader, sheet, result, study, discovery, regions, out.layout,
                local_rows, local_cells, first_row, last_row, first_col, last_col,
            )
        return formulas, study, scan_outputs

    # Standard bounded single-pass scan across all visible sheets before loading sharedStrings
    if stage_hook:
        stage_hook("ingest_single_pass")
    outputs = {}
    for sheet in reader.sheets:
        if cancellation is not None:
            cancellation.check()
        if not reader.accessible(sheet) or reader.read_limit:
            continue
        out = scan_worksheet_single_pass(
            package, sheet, policy, result, counters,
            reader.styles, reader.formats, reader.date1904,
            source_sha256=source_hash, chunk_rows=8192,
            cancellation=cancellation, collect_batches=bool(policy.values),
            collect_formulas=True,
        )
        if "cell_budget" in result.partial:
            reader.read_limit = True
        if not out.protected_aborted:
            outputs[sheet.alias] = out

    if policy.values and has_sst:
        if stage_hook:
            stage_hook("load_shared_strings")
        restricted_pool = any(
            s.protected or s.visibility != "visible" or s.kind not in ("worksheet", "chartsheet")
            or s.hidden_rows or s.hidden_columns
            for s in reader.sheets
        )
        if restricted_pool and not policy.allow_visible_shared_strings:
            reader.strings.available = False
            result.partial.add("shared_strings_restricted")
        elif restricted_pool:
            if reader.read_limit:
                reader.strings.available = False
                result.partial.add("shared_strings_restricted")
            else:
                parts = reader.linked("sharedStrings", "shared_strings")
                if len(parts) != 1:
                    raise AuditError("relationship_id")
                needed = set()
                for out in outputs.values():
                    needed.update(out.sst_indices_needed)
                reader.strings = Strings(package.limits, policy.scratch, stack, result, scoped=True)
                si_counter = -1
                accepted = []

                def allow_si(_attrs):
                    nonlocal si_counter
                    si_counter += 1
                    if si_counter in needed:
                        accepted.append(si_counter)
                        return True
                    return False

                pos = 0
                for path, e in reader.spreadsheet(parts[0], "sst", retain=("si",), conditional={"si": allow_si}):
                    idx = accepted[pos]
                    pos += 1
                    reader.strings.add_at(idx, rich_text(e, path[-1][1:].split("}", 1)[0]))
                    if not reader.strings.available:
                        break
                reader.strings.finish()
                reader.strings_scoped_count = len(needed)
                result.partial.add("shared_strings_scoped_visible_only")
        else:
            reader.load_strings()

        for out in outputs.values():
            resolve_batch_shared_strings(out.batches, reader.strings, counters)

    if stage_hook:
        stage_hook("reduce_profile_and_architecture")
    formulas = FormulaAudit(reader)
    study = Study(reader) if policy.architecture else None
    uninterpreted_kinds = {"unknown", "unsupported", "unavailable", "date_fictitious", "date_serial"}
    for sheet in reader.sheets:
        if cancellation is not None:
            cancellation.check()
        result.add("Structure", sheet.alias, "visibility", sheet.visibility, n=1)
        if reader.workbook_protected or sheet.protected:
            result.add("Structure", sheet.alias, "worksheet_scan", state="not_available", note="restricted")
        if not reader.accessible(sheet):
            if not reader.workbook_protected and not sheet.protected:
                result.add("Structure", sheet.alias, "worksheet_scan", state="not_available",
                           note="restricted" if sheet.visibility != "visible" else "worksheet_unavailable")
            if sheet.visibility not in ("hidden", "veryHidden") and sheet.kind != "chartsheet":
                result.partial.add("worksheet_unavailable")
            continue

        out = outputs.get(sheet.alias)
        tables = reader.tables(sheet)
        s_overrides = (bound_overrides or {}).get(sheet.alias, ())
        discovery = Discovery(reader, sheet, tables, study, manual_overrides=s_overrides) if study else None
        budget = DistinctBudget(reader.package.limits.distinct * 4)
        columns_left = reader.package.limits.columns * 2
        regions = []
        columns_left = _emit_sheet_header_and_tables(
            reader, sheet, tables, result, formulas, discovery, regions, budget, columns_left
        )
        formulas.begin_sheet()

        if out is None:
            if discovery:
                discovery.finish()
            _emit_sheet_footer(reader, sheet, result, study, discovery, regions, Counter(), 0, 0, None, None, None, None)
            continue

        if not policy.values:
            for fcell in out.formula_cells:
                formulas.observe(sheet, fcell)
            reader.scanned_rows += out.scanned_rows
            reader.scanned_cells += out.scanned_cells
            if discovery:
                discovery.finish()
            _emit_sheet_footer(
                reader, sheet, result, study, discovery, regions, out.layout,
                out.scanned_rows, out.scanned_cells, out.first_row, out.last_row, out.first_col, out.last_col,
            )
            continue

        layout = Counter(out.layout)
        restricted_sorted = sorted(out.restricted_rows)
        r_idx = 0
        r_len = len(restricted_sorted)
        local_rows = 0
        local_cells = 0
        first_row = last_row = first_col = last_col = None

        def _process_row(row):
            nonlocal local_rows, local_cells, first_row, last_row, first_col, last_col
            if discovery is not None:
                discovery.observe(row)
            if row.restricted:
                return
            local_rows += 1
            local_cells += len(row.cells)
            if row.cells:
                first_row = first_row or row.number
                last_row = row.number
                low, high = row.cells[0].col, row.cells[-1].col
                first_col = low if first_col is None else min(first_col, low)
                last_col = high if last_col is None else max(last_col, high)
                for cell in row.cells:
                    if cell.kind in uninterpreted_kinds:
                        layout["uninterpreted_cells"] += 1
            if not discovery and not tables and not regions and local_rows <= 32:
                if candidate := candidate_table(row):
                    regions.append(Region(candidate, reader.package.limits, budget, 1, candidate=True))
                    for c, name in enumerate(candidate.labels[:reader.package.limits.columns], 1):
                        classify(formulas, f"{sheet.alias}/T001/C{c:03}", name, "density_header")
            for region in regions:
                region.observe(row)

        want_arch = policy.architecture
        for b in out.batches:
            b_cols = b.cols
            b_kinds = b.kinds
            b_vals = b.values
            b_rtypes = b.raw_types
            b_rvals = b.raw_values
            b_styles = b.styles
            b_fids = b.format_ids
            b_fcodes = b.format_codes
            b_forms = b.formulas
            b_fkinds = b.formula_kinds
            b_sis = b.shared_indices
            b_franges = b.formula_ranges
            b_cflags = b.cached_flags
            b_fopts = b.formula_options
            for idx_in_b, row_num in enumerate(b.row_numbers):
                while r_idx < r_len and restricted_sorted[r_idx] < row_num:
                    _process_row(Row(sheet.alias, restricted_sorted[r_idx], (), True))
                    r_idx += 1
                start_i, end_i = b.row_slices[idx_in_b]
                row_cells = tuple(
                    Cell(
                        row_num, b_cols[i], b_kinds[i], b_vals[i],
                        b_rvals[i] if b_rtypes[i] == "n" else None,
                        b_forms[i], b_fkinds[i], b_sis[i], b_franges[i], b_cflags[i],
                        b_rtypes[i] if want_arch else None,
                        b_rvals[i] if want_arch else None,
                        b_styles[i] if want_arch else None,
                        b_fids[i], b_fcodes[i], b_fopts[i],
                    )
                    for i in range(start_i, end_i)
                )
                _process_row(Row(sheet.alias, row_num, row_cells))
        while r_idx < r_len:
            _process_row(Row(sheet.alias, restricted_sorted[r_idx], (), True))
            r_idx += 1
        if cache_canon and "cell_budget" not in result.partial:
            for b in out.batches:
                staging_session.stage_canonical_batch(sheet.alias, b)
        for fcell in out.formula_cells:
            formulas.observe(sheet, fcell)
        reader.scanned_rows += local_rows
        reader.scanned_cells += local_cells
        if discovery:
            discovery.finish()
            if stage_rel and not staging_session.memory_budget_exceeded:
                resolved_on_sheet = [
                    r for r in result.regions
                    if r.sheet == sheet.alias and r.resolved and r.rows >= 2
                ]
                _stage_resolved_region_batches(staging_session, resolved_on_sheet, out.batches, cancellation)
        _emit_sheet_footer(
            reader, sheet, result, study, discovery, regions, layout,
            local_rows, local_cells, first_row, last_row, first_col, last_col,
        )
    return formulas, study, outputs


def analyze(stream, policy, limits):
    start = perf_counter()
    result = AnalysisResult(policy.mode, limits, report_policy=policy.report_policy,
                            resource_profile=policy.resource_profile)
    use_v2 = getattr(policy, "engine", "auto") in ("auto", "v2") and policy.structure
    cancellation = getattr(policy, "cancellation", None)
    with ExitStack() as stack, localcontext() as context:
        context.prec = 50
        package = stack.enter_context(Package(stream, limits))
        result.add("Summary", "Workbook", "archive_bytes", package.size, n=1)
        result.add("Summary", "Workbook", "expanded_bytes", package.expanded, n=len(package.members))
        result.add("Summary", "Workbook", "entries", len(package.members), n=len(package.members))
        if security.DefusedXMLParser is None:
            result.partial.add("xml_dependency")
            result.export_blocks.add("xml_dependency")
        else:
            if cancellation is not None:
                cancellation.check()
            reader = WorkbookReader(package, policy, result, stack)
            if use_v2:
                reader.load_metadata()
            else:
                reader.load()
            bound_overrides = None
            raw_ov = getattr(policy, "region_overrides", None)
            if raw_ov is not None:
                from .v2.regions import validate_and_bind_overrides
                ov_sha, ov_items = raw_ov
                actual_sha = None
                if ov_sha is not None:
                    actual_sha = security.digest(stream, limits.archive_bytes).hex()
                bound_overrides = validate_and_bind_overrides(ov_sha, ov_items, reader, actual_sha)
            staging_session = getattr(policy, "staging_session", None)
            if use_v2 and policy.architecture and staging_session is None and limits.relation_rows >= 512:
                from .v2.staging import AuthorizedStagingSession, StagingConfig
                mem_mb = getattr(policy, "memory_limit_mb", None) or 256
                st_cfg = StagingConfig(
                    memory_budget_bytes=mem_mb * 1024 * 1024,
                    disk_budget_bytes=limits.disk_bytes,
                    threads=getattr(policy, "threads", None) or 4,
                    allow_temp_storage=bool(policy.scratch),
                    temp_root=policy.scratch,
                    allow_persistent_export=False,
                )
                staging_session = stack.enter_context(AuthorizedStagingSession(st_cfg, limits=limits))
            for key in COMPONENTS:
                n = reader.counts[key]
                state = "detected_not_parsed" if n and key in ("vba", "data_model", "power_query", "pivots",
                    "pivot_caches", "pivot_records", "external_workbooks", "charts", "query_tables") else "exact"
                result.add("Structure", "Workbook", key, n, state, n)
            visible = Counter(sheet.visibility for sheet in reader.sheets)
            for key in ("visible", "hidden", "veryHidden", "unknown"):
                result.add("Structure", "Workbook", key, visible[key], n=len(reader.sheets))
            result.add("Structure", "Workbook", "workbook_protection", int(reader.workbook_protected), n=1)
            if policy.structure and not reader.workbook_protected:
                result.add("Structure", "Workbook", "date_system", 1904 if reader.date1904 else 1900, n=1)
                result.add("Structure", "Workbook", "cell_styles", reader.counts["cell_styles"], n=1)
                scan_outputs = {}
                if use_v2:
                    formulas, study, scan_outputs = _audit_sheets_v2(
                        reader, result, package, policy, stack,
                        bound_overrides=bound_overrides, staging_session=staging_session,
                    )
                else:
                    formulas = FormulaAudit(reader)
                    study = Study(reader) if policy.architecture else None
                    audit_sheets(reader, formulas, study, bound_overrides=bound_overrides)
                if use_v2:
                    from .v2.inventory import build_workbook_inventory
                    build_workbook_inventory(reader, scan_outputs, result)
                if reader.counts["power_query"] or reader.counts["data_model"]:
                    result.partial.add("binary_components")
                if formulas.sheet_vertices:
                    audit_names(reader, formulas)
                    inspect_formulas(formulas, "partial" if reader.read_limit else "exact")
                    if study:
                        link_kpis(result, formulas)
                    else:
                        for source, kind, evidence in formulas.candidates:
                            result.add("KPI Candidates", source, kind, 1, "candidate", 1, evidence)
                    add_findings(result, formulas)
                if study:
                    cov = dict(study.coverage)
                    cov["total_scanned_cells"] = reader.scanned_cells
                    cov["restricted_sheets"] = sum(
                        1 for s in reader.sheets
                        if s.visibility != "visible" or s.protected or reader.workbook_protected
                    )
                    cov["hidden_area_sheets"] = sum(
                        1 for s in reader.sheets if s.hidden_rows or s.hidden_columns
                    )
                    cov["hidden_cells_excluded"] = bool(cov["restricted_sheets"] or cov["hidden_area_sheets"])
                    cov["hidden_cell_count"] = "restricted_not_disclosed" if cov["hidden_cells_excluded"] else 0
                    cov["footer_coords"] = list(study.footer_coords)
                    cov["standalone_formula_coords"] = list(study.standalone_formula_coords)
                    cov["workbook_scan_coverage"] = "partial" if (reader.read_limit or cov["restricted_sheets"] or cov["hidden_area_sheets"]) else "exact"
                    cov["selected_region_extraction_coverage"] = "not_run" if policy.mode != "export" else "pending"
                    result.coverage = cov
                    scan_state = cov["workbook_scan_coverage"]
                    for bucket in ("resolved_region_header_cells", "resolved_region_body_cells",
                                   "excluded_subtotal_footer_cells", "unresolved_region_cells",
                                   "standalone_formula_cells", "other_non_tabular_cells"):
                        extra_note = ""
                        if bucket == "excluded_subtotal_footer_cells" and study.footer_coords:
                            extra_note = "excluded_coords=" + ", ".join(study.footer_coords[:8])
                        elif bucket == "standalone_formula_cells" and study.standalone_formula_coords:
                            extra_note = "formula_coords=" + ", ".join(study.standalone_formula_coords[:8])
                        result.add("AS-IS", "Workbook", bucket, cov.get(bucket, 0), scan_state,
                                   reader.scanned_cells, extra_note)
                    result.add("AS-IS", "Workbook", "absent_body_positions", cov.get("absent_body_positions", 0),
                               scan_state, None, "distinct_from_present_cells")
                    discover_relationships(result)
                    if use_v2 and policy.mode == "architecture" and staging_session is not None and limits.relation_rows >= 512:
                        from .v2.discovery_engine import run_two_stage_discovery
                        run_two_stage_discovery(result, staging_session, limits, cancellation)
                    result.export_blocks.update(result.partial & {"table_unavailable", "cell_budget", "region_budget",
                                                                    "worksheet_unavailable", "hidden_scope"})
                audit_connections(reader)
                audit_vba(reader)
                if use_v2 and study is not None:
                    from .v2.classifier import classify_workbook
                    from .v2.lineage import build_workbook_lineage
                    from .v2.schema_advisor import advise_schema
                    classify_workbook(result, reader, result.inventory, formulas, result.relational_report)
                    build_workbook_lineage(result, reader, formulas, result.inventory, result.relational_report)
                    src_hex = getattr(staging_session, "source_sha256", "") if staging_session is not None else ""
                    advise_schema(result, source_hash=src_hex, inventory=result.inventory, lineage=result.lineage)
                result.add("Summary", "Workbook", "scanned_rows", reader.scanned_rows,
                           "partial" if reader.read_limit else "exact", reader.scanned_rows)
                result.add("Summary", "Workbook", "scanned_cells", reader.scanned_cells,
                           "partial" if reader.read_limit else "exact", reader.scanned_cells)
                result.add("Audit Limits", "Workbook", "scratch_bytes", reader.strings.disk, n=1)
                if reader.strings_scoped_count is not None:
                    result.add("Audit Limits", "Workbook", "shared_strings_scoped",
                               reader.strings_scoped_count, "exact",
                               reader.strings_scoped_count, "visible_cells_only")
            elif policy.structure and reader.workbook_protected:
                result.partial.add("workbook_restricted")
                result.export_blocks.add("workbook_restricted")
                if use_v2:
                    from .v2.inventory import build_workbook_inventory
                    build_workbook_inventory(reader, {}, result)
        result.add("Audit Limits", "Workbook", "read_bytes", package.read_bytes, n=1)
        result.add("Audit Limits", "Workbook", "xml_nodes", package.nodes, n=1)
    result.seconds = perf_counter() - start
    return result
