"""Coordinate restricted readers and reduce observations into public audit metrics."""
from contextlib import ExitStack, contextmanager, redirect_stdout, redirect_stderr
from collections import Counter
from decimal import localcontext
from io import BytesIO
import logging
from time import perf_counter
import re
import warnings

from .extractor import WorkbookReader, rectangle, integer, local
from .formulas import FormulaAudit, UNRESOLVED, graph_stats, QUAL, unquote_sheet
from .models import AnalysisResult
from .profiling import DistinctBudget, Region, candidate_table
from .security import AuditError, Package
from . import security
from .intelligence import Discovery, Study
from .optimizer import discover_relationships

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
        try:
            with quiet_optional_parser():
                import olefile
                from oletools.olevba import VBA_Parser
        except ImportError:
            reason = "vba_dependency"
        else:
            reason = "vba_unavailable"
            try:
                binary = reader.package.binary(parts[0])
                if not binary.startswith(bytes.fromhex("d0cf11e0a1b11ae1")):
                    raise AuditError("vba_unavailable", 3)
                with quiet_optional_parser(), olefile.OleFileIO(BytesIO(binary)) as ole:
                    projects = [p for p in ole.listdir(streams=True, storages=False)
                                if p[-1].casefold() == "project"]
                    if len(projects) != 1 or ole.get_size(projects[0]) > 65536:
                        raise AuditError("vba_unavailable", 3)
                    project = ole.openstream(projects[0]).read()
                    if (b"\x00" in project or not re.search(rb"(?mi)^\s*(?:Module|Class|Document)=", project)
                        or re.search(rb"(?mi)^\s*(?:DPB|CMG|GC)\s*=", project)):
                        raise AuditError("vba_protection_unknown", 3)
                    streams = ole.listdir(streams=True, storages=False)
                    if len(streams) > 128 or any(ole.get_size(p) > 32768 for p in streams):
                        raise AuditError("optional_limit", 3)
                counts = Counter()
                size = 0
                visible = {sheet.name.casefold():sheet.alias for sheet in reader.sheets if reader.accessible(sheet)}
                targets = set()
                with quiet_optional_parser():
                    parser = VBA_Parser("project.bin", data=binary, relaxed=False,
                                        encoding="utf-8", disable_pcode=True)
                    try:
                        for _, _, _, source in parser.extract_macros():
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
                    finally:
                        parser.close()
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


def audit_sheets(reader, formulas, study=None):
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
        discovery = Discovery(reader, sheet, tables, study) if study else None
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


def analyze(stream, policy, limits):
    start = perf_counter()
    result = AnalysisResult(policy.mode, limits, report_policy=policy.report_policy,
                            resource_profile=policy.resource_profile)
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
            reader = WorkbookReader(package, policy, result, stack)
            reader.load()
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
                formulas = FormulaAudit(reader)
                study = Study(reader) if policy.architecture else None
                audit_sheets(reader, formulas, study)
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
                    result.export_blocks.update(result.partial & {"table_unavailable", "cell_budget", "region_budget",
                                                                    "worksheet_unavailable", "hidden_scope"})
                audit_connections(reader)
                audit_vba(reader)
                result.add("Summary", "Workbook", "scanned_rows", reader.scanned_rows,
                           "partial" if reader.read_limit else "exact", reader.scanned_rows)
                result.add("Summary", "Workbook", "scanned_cells", reader.scanned_cells,
                           "partial" if reader.read_limit else "exact", reader.scanned_cells)
                result.add("Audit Limits", "Workbook", "scratch_bytes", reader.strings.disk, n=1)
            elif policy.structure and reader.workbook_protected:
                result.partial.add("workbook_restricted")
                result.export_blocks.add("workbook_restricted")
        result.add("Audit Limits", "Workbook", "read_bytes", package.read_bytes, n=1)
        result.add("Audit Limits", "Workbook", "xml_nodes", package.nodes, n=1)
    result.seconds = perf_counter() - start
    return result
