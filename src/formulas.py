"""Conservative Excel A1 lexical analysis and bounded static dependency graphs."""
from collections import Counter, deque
from dataclasses import dataclass
from hashlib import blake2b
import re

from .extractor import MAX_COL, MAX_ROW, coord, rectangle

KNOWN = set("""
ABS ACOS AND AVERAGE AVERAGEIF AVERAGEIFS CEILING CHOOSE COLUMN COLUMNS CONCAT CONCATENATE
COUNT COUNTA COUNTBLANK COUNTIF COUNTIFS DATE DATEDIF DATEVALUE DAY EDATE EOMONTH ERROR.TYPE
EXACT FILTER FIND FLOOR FORMULATEXT HLOOKUP HYPERLINK IF IFERROR IFNA IFS INDEX INDIRECT
INT ISBLANK ISERROR ISNA ISNUMBER ISTEXT LARGE LEFT LEN LET LOG LOOKUP LOWER MATCH MAX MEDIAN
MID MIN MOD MONTH NETWORKDAYS NOT NOW NPV OFFSET OR PERCENTILE PIVOTBY POWER PRODUCT RAND
RANDARRAY RANDBETWEEN REPLACE RIGHT ROUND ROUNDDOWN ROUNDUP ROW ROWS SEARCH SEQUENCE
SIGN SMALL SORT SORTBY SQRT STDEV STDEV.P STDEV.S SUBTOTAL SUM SUMIF SUMIFS SUMPRODUCT
SWITCH TEXT TEXTAFTER TEXTBEFORE TEXTJOIN TODAY TRANSPOSE TRIM UNIQUE UPPER VALUE VAR.P
VAR.S VLOOKUP WEEKDAY WORKDAY XIRR XLOOKUP XMATCH YEAR GROUPBY TAKE DROP VSTACK HSTACK
CELL INFO LAMBDA MAP REDUCE SCAN BYROW BYCOL ARRAYTOTEXT ISREF GETPIVOTDATA
""".split())
VOLATILE = {"NOW", "TODAY", "RAND", "RANDARRAY", "RANDBETWEEN", "OFFSET", "INDIRECT", "CELL", "INFO"}
DYNAMIC = {"INDIRECT", "OFFSET", "FILTER", "SORT", "SORTBY", "UNIQUE", "SEQUENCE", "RANDARRAY",
           "TRANSPOSE", "LAMBDA", "LET", "TAKE", "DROP", "VSTACK", "HSTACK", "MAP", "REDUCE",
           "SCAN", "BYROW", "BYCOL", "GROUPBY", "PIVOTBY"}
UNRESOLVED = tuple(sorted({
    "external", "structured", "dynamic", "ambiguous", "unknown_function", "missing_sheet",
    "restricted_sheet", "unsupported_syntax", "shared_anchor", "formula_limit", "array_or_table",
    "named", "three_d", "spill",
}))
FULL_COL = re.compile(r"\$?[A-Za-z]{1,3}:\$?[A-Za-z]{1,3}(?![\w.$])")
FULL_ROW = re.compile(r"\$?[1-9]\d{0,6}:\$?[1-9]\d{0,6}(?![\w.$])", re.ASCII)
REF = re.compile(r"\$?[A-Za-z]{1,3}\$?[1-9]\d{0,6}(?::\$?[A-Za-z]{1,3}\$?[1-9]\d{0,6})?(?![\w.$])")
QUAL = re.compile(r"('(?:[^']|'')+'|(?:\[[^\]]+\])?(?:[\w.\\]+)(?::[\w.\\]+)?)!")
WORD = re.compile(r"[\w.\\]+")
NUMBER = re.compile(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?(?![\w.])")
STRING = re.compile(r'"(?:[^"]|"")*"')
ERROR = re.compile(r"#(?:REF!|N/A|VALUE!|DIV/0!|NAME\?|NUM!|NULL!|SPILL!|CALC!)", re.I)
CALLSPACE = re.compile(r"\s*\(")
SPACE = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class Reference:
    sheet: str | None
    kind: str
    first: tuple[int, int] | None = None
    last: tuple[int, int] | None = None


@dataclass(frozen=True, slots=True)
class Shape:
    refs: tuple[Reference, ...]
    functions: Counter
    reasons: set
    depth: int
    signature: bytes
    operator: str | None
    symbols: tuple = ()


def unquote_sheet(raw):
    if raw and raw.startswith("'") and raw.endswith("'") and len(raw) >= 2:
        return raw[1:-1].replace("''", "'")
    return raw


def coordinate_shape(raw, origin, shift):
    point = coord(raw)
    if point is None:
        return None, ""
    row, col = point
    col_absolute = raw.startswith("$")
    row_absolute = "$" in raw.lstrip("$")
    target = row + (0 if row_absolute else shift[0]), col + (0 if col_absolute else shift[1])
    template = (row if row_absolute else row - origin[0], col if col_absolute else col - origin[1],
                row_absolute, col_absolute)
    if not 1 <= target[0] <= MAX_ROW or not 1 <= target[1] <= MAX_COL:
        return None, ""
    return target, str(template)


def shape(formula, origin, shift=(0, 0)):
    refs, reasons, functions, symbols = [], set(), Counter(), []
    if not formula or not formula.strip() or len(formula) > 8192:
        reason = "formula_limit" if formula and len(formula) > 8192 else "unsupported_syntax"
        return Shape((), functions, {reason}, 0, b"", None)
    signature = blake2b(digest_size=16)
    parens = []
    max_depth = function_depth = 0
    operator = None
    position = int(formula.startswith("="))
    while position < len(formula):
        ch = formula[position]
        if ch.isspace():
            end = SPACE.match(formula, position).end()
            if position and formula[position-1] not in "( ,;+-*/^&=<>" and formula[end:end+1] not in (
                "", ")", ",", ";", "+", "-", "*", "/", "^", "&", "=", "<", ">", "%"
            ):
                reasons.add("ambiguous")
            position = end
            continue
        if match := STRING.match(formula, position):
            signature.update(b"<text>")
            position = match.end()
            continue
        if match := ERROR.match(formula, position):
            reasons.add("ambiguous")
            signature.update(b"<error>")
            position = match.end()
            continue
        word = WORD.match(formula, position)
        if word and not word[0][0].isdigit() and (call := CALLSPACE.match(formula, word.end())):
            name = word[0].upper().removeprefix("_XLFN.").removeprefix("_XLWS.")
            functions[name if name in KNOWN else "other"] += 1
            if name not in KNOWN:
                reasons.add("unknown_function")
            if name in DYNAMIC:
                reasons.add("dynamic")
            parens.append(True)
            function_depth += 1
            max_depth = max(max_depth, function_depth)
            signature.update(("(" + name).encode())
            position = call.end()
            continue
        qualifier = QUAL.match(formula, position)
        cursor = qualifier.end() if qualifier else position
        sheet = unquote_sheet(qualifier[1]) if qualifier else None
        for matcher, kind in ((FULL_COL, "full_column"), (FULL_ROW, "full_row"), (REF, "cell")):
            match = matcher.match(formula, cursor)
            if match is None:
                continue
            position = match.end()
            if sheet and ("[" in sheet or ":" in sheet or "]" in sheet):
                reasons.add("external" if "[" in sheet else "three_d")
                symbols.append(("external" if "[" in sheet else "three_d", sheet, match[0]))
                signature.update(b"<qualified>")
                break
            left, sep, right = match[0].partition(":")
            if kind == "cell":
                a, a_shape = coordinate_shape(left, origin, shift)
                b, b_shape = coordinate_shape(right, origin, shift) if sep else (None, "")
                if a is None or (sep and b is None):
                    reasons.add("ambiguous")
                    break
                refs.append(Reference(sheet, "range" if sep else "cell", a, b))
                signature.update(repr((sheet, a_shape, b_shape)).encode())
            else:
                if kind == "full_column":
                    valid = coord(left + "1") and coord(right + "1")
                else:
                    valid = coord("A" + left) and coord("A" + right)
                if valid:
                    refs.append(Reference(sheet, kind))
                    symbols.append(("full_ref", sheet, match[0]))
                    signature.update(repr((sheet, kind, match[0])).encode())
                else:
                    reasons.add("ambiguous")
            break
        else:
            if qualifier:
                if sheet and ("[" in sheet or ":" in sheet):
                    reasons.add("external" if "[" in sheet else "three_d")
                    symbols.append(("external" if "[" in sheet else "three_d", sheet, ""))
                    position = cursor
                elif name := WORD.match(formula, cursor):
                    symbols.append(("named", sheet, name[0]))
                    reasons.add("named")
                    position = name.end()
                else:
                    reasons.add("ambiguous")
                    position = cursor
            elif ch == "[" or (word and formula[word.end():word.end()+1] == "["):
                start = position
                if word and ch != "[":
                    position = word.end()
                depth = 0
                for end in range(position, len(formula)):
                    if formula[end] == "[" and (end == 0 or formula[end-1] != "'"):
                        depth += 1
                    elif formula[end] == "]" and (end == 0 or formula[end-1] != "'"):
                        depth -= 1
                        if not depth:
                            position = end + 1
                            break
                else:
                    position = len(formula)
                    reasons.add("unsupported_syntax")
                reasons.add("structured")
                symbols.append(("structured", None, formula[start:position]))
                signature.update(b"<structured>")
            elif match := NUMBER.match(formula, position):
                signature.update(b"<number>")
                position = match.end()
            elif word:
                if word[0].upper() not in ("TRUE", "FALSE"):
                    reasons.add("named")
                    symbols.append(("named", None, word[0]))
                signature.update(word[0].upper().encode())
                position = word.end()
            else:
                if ch == "(":
                    parens.append(False)
                elif ch == ")":
                    if not parens:
                        reasons.add("unsupported_syntax")
                    else:
                        function_depth -= parens.pop()
                elif ch in "#@":
                    reasons.add("spill" if ch == "#" else "dynamic")
                elif ch not in "+-*/^&=<>,;%":
                    reasons.add("unsupported_syntax")
                if not parens and ch in "-/":
                    operator = "difference" if ch == "-" else "division"
                signature.update(ch.encode())
                position += 1
    if parens:
        reasons.add("unsupported_syntax")
    if "unsupported_syntax" in reasons:
        refs.clear()
    return Shape(tuple(refs), functions, reasons, max_depth, signature.digest(), operator, tuple(symbols))


def bounded_ref(sheet, r1, c1, r2, c2):
    if r2 < r1 or c2 < c1:
        return None
    if (r1, c1) == (r2, c2):
        return Reference(sheet.name, "cell", (r1, c1))
    return Reference(sheet.name, "range", (r1, c1), (r2, c2))


def structured_ref(text, current, point, table_index):
    prefix, _, suffix = text.partition("[")
    if not suffix.endswith("]"):
        return None
    selector = suffix[:-1]
    if prefix:
        choices = table_index.get(prefix.casefold(), ())
    else:
        choices = [entry for entry in table_index.get("", ()) if entry[0] is current
                   and entry[1].first_row <= point[0] <= entry[1].last_row
                   and entry[1].first_col <= point[1] <= entry[1].last_col]
    if len(choices) != 1:
        return None
    sheet, table = choices[0]
    section, column = "#data", None
    if selector.startswith("@"):
        section, column = "#this row", selector[1:].removeprefix("[").removesuffix("]")
    elif match := re.fullmatch(r"\[(#[A-Za-z ]+)\],\[([^\[\]]+)\]", selector):
        section, column = match[1].casefold(), match[2]
    elif selector.startswith("#"):
        section = selector.casefold()
    elif "[" not in selector and "]" not in selector and selector:
        column = selector
    else:
        return None
    r1, r2 = {
        "#all": (table.first_row, table.last_row),
        "#data": (table.first_row+table.headers, table.last_row-table.totals),
        "#headers": (table.first_row, table.first_row+table.headers-1),
        "#totals": (table.last_row-table.totals+1, table.last_row),
        "#this row": (point[0], point[0]),
    }.get(section, (1, 0))
    if section == "#this row" and (sheet is not current or not
            table.first_row+table.headers <= point[0] <= table.last_row-table.totals):
        return None
    c1, c2 = table.first_col, table.last_col
    if column is not None:
        matches = [index for index, label in enumerate(table.labels) if label.casefold() == column.casefold()]
        if len(matches) != 1:
            return None
        c1 = c2 = c1 + matches[0]
    return bounded_ref(sheet, r1, c1, r2, c2)


def graph_stats(vertices, edges):
    """Iterative Kosaraju SCC and Kahn longest-path length in edges."""
    edge_set = set(edges)
    forward = {v: [] for v in vertices}
    reverse = {v: [] for v in vertices}
    for source, target in edge_set:
        forward[source].append(target)
        reverse[target].append(source)
    seen, finish = set(), []
    for root in forward:
        if root in seen:
            continue
        seen.add(root)
        stack = [(root, iter(forward[root]))]
        while stack:
            v, neighbors = stack[-1]
            child = next(neighbors, None)
            if child is None:
                stack.pop()
                finish.append(v)
            elif child not in seen:
                seen.add(child)
                stack.append((child, iter(forward[child])))
    seen.clear()
    cycles = []
    for root in reversed(finish):
        if root in seen:
            continue
        stack, component = [root], []
        seen.add(root)
        while stack:
            v = stack.pop()
            component.append(v)
            for child in reverse[v]:
                if child not in seen:
                    seen.add(child)
                    stack.append(child)
        if len(component) > 1 or (root, root) in edge_set:
            cycles.append(tuple(component))
    incoming = {v: len(reverse[v]) for v in forward}
    distance = dict.fromkeys(forward, 0)
    queue = deque(v for v in forward if not incoming[v])
    while queue:
        source = queue.popleft()
        for target in forward[source]:
            distance[target] = max(distance[target], 1 + distance[source])
            incoming[target] -= 1
            if not incoming[target]:
                queue.append(target)
    return forward, reverse, cycles, None if cycles or not forward else max(distance.values())


class FormulaAudit:
    def __init__(self, reader):
        self.reader = reader
        self.result = reader.result
        self.limits = reader.package.limits
        self.sheets = {s.name.casefold(): s for s in reader.sheets}
        self.sheet_vertices = {s.alias for s in reader.sheets if reader.accessible(s)}
        self.sheet_edges = set()
        self.vertices = set()
        self.edges = set()
        self.anchors = {}
        self.patterns = Counter()
        self.functions = Counter()
        self.stats = Counter()
        self.unresolved = Counter()
        self.candidates = []
        self.candidate_shapes = set()
        self.name_index = {}
        self.table_index = {}
        self.range_edges = []
        self.resolved_named_edges = []
        self.resolved_structured_edges = []
        self.formula_region_cells = []
        if reader.policy.architecture:
            for label, scope, target in reader.defined:
                scope_alias = reader.sheets[int(scope)].alias if scope is not None else None
                key = (scope_alias, label.casefold())
                self.name_index[key] = target if key not in self.name_index else None
            for sheet in reader.sheets:
                if reader.accessible(sheet):
                    for table in reader.tables(sheet):
                        if table.name:
                            self.table_index.setdefault(table.name.casefold(), []).append((sheet, table))
                        self.table_index.setdefault("", []).append((sheet, table))
        self.lineage = []

    def begin_sheet(self):
        self.anchors.clear()
        self.candidate_shapes.clear()

    def observe(self, sheet, cell):
        if cell.formula is None:
            return
        self.stats["formulas"] += 1
        self.stats["cached_formulas"] += cell.cached
        current = (cell.row, cell.col)
        origin = current
        shift = (0, 0)
        text = cell.formula
        if cell.formula_kind == "shared":
            self.stats["shared_formulas"] += 1
            index = cell.shared_index
            if text and index is not None and len(index) <= 16:
                bounds = rectangle(cell.formula_range)
                if len(self.anchors) >= self.limits.shared_formulas:
                    self.result.partial.add("shared_formula_budget")
                elif bounds and index not in self.anchors and len(text) <= 8192:
                    self.anchors[index] = (current, bounds, text)
                else:
                    self.anchors.pop(index, None)
                    self.unresolved["shared_anchor"] += 1
                    self.stats["unresolved_formulas"] += 1
                    return
            elif index in self.anchors:
                origin, bounds, text = self.anchors[index]
                if not (bounds[0] <= current[0] <= bounds[2] and bounds[1] <= current[1] <= bounds[3]):
                    self.unresolved["shared_anchor"] += 1
                    self.stats["unresolved_formulas"] += 1
                    return
                shift = current[0]-origin[0], current[1]-origin[1]
            else:
                self.unresolved["shared_anchor"] += 1
                self.stats["unresolved_formulas"] += 1
                return
        parsed = shape(text, origin, shift)
        if cell.formula_kind not in ("normal", "shared"):
            parsed.reasons.add("array_or_table")
        self.functions.update(parsed.functions)
        self.stats["max_depth"] = max(self.stats["max_depth"], parsed.depth)
        self.stats["volatile_formulas"] += bool(VOLATILE.intersection(parsed.functions))
        self.stats["dynamic_formulas"] += "dynamic" in parsed.reasons
        if parsed.signature and not parsed.reasons:
            if parsed.signature in self.patterns or len(self.patterns) < self.limits.patterns:
                self.patterns[parsed.signature] += 1
            else:
                self.result.partial.add("formula_pattern_budget")
        node = (sheet.alias, *current)
        if len(self.vertices) < self.limits.graph_edges or node in self.vertices:
            self.vertices.add(node)
        else:
            self.result.partial.add("cell_graph_budget")
        sources = set()
        references = list(parsed.refs)
        if self.reader.policy.architecture and "unsupported_syntax" not in parsed.reasons:
            for reason in ("named", "structured"):
                symbols = [(qualifier, token) for key, qualifier, token in parsed.symbols if key == reason]
                resolved = [self.resolve_symbol(reason, qualifier, token, sheet, current) for qualifier, token in symbols]
                references.extend(ref for ref in resolved if ref is not None)
                if symbols and all(ref is not None for ref in resolved):
                    parsed.reasons.discard(reason)
                    self.stats[f"resolved_{reason}"] += len(resolved)
                    for (qual_tok, sym_tok), ref_item in zip(symbols, resolved, strict=True):
                        if ref_item is not None and len(self.range_edges) < self.limits.graph_edges:
                            edge_rec = {
                                "kind": reason,
                                "symbol": sym_tok,
                                "source_sheet": ref_item.sheet,
                                "first": ref_item.first,
                                "last": ref_item.last,
                                "target_sheet": sheet.alias,
                                "target_cell": current,
                            }
                            if reason == "named" and len(self.resolved_named_edges) < 1024:
                                self.resolved_named_edges.append(edge_rec)
                            elif reason == "structured" and len(self.resolved_structured_edges) < 1024:
                                self.resolved_structured_edges.append(edge_rec)
        for reference in references:
            source = sheet if reference.sheet is None else self.sheets.get(reference.sheet.casefold())
            if source is None:
                parsed.reasons.add("missing_sheet")
                continue
            if source.alias not in self.sheet_vertices:
                parsed.reasons.add("restricted_sheet")
                continue
            if self.reader.policy.restricted_cells and any(
                reference.first and reference.first[1] <= hi and (reference.last or reference.first)[1] >= lo
                for lo, hi in source.hidden_columns
            ):
                parsed.reasons.add("restricted_sheet")
                continue
            sources.add(source.alias)
            if reference.kind in ("full_column", "full_row"):
                self.stats[reference.kind] += 1
            if source.alias != sheet.alias:
                self.insert(self.sheet_edges, (source.alias, sheet.alias), "sheet_graph_budget")
            if len(self.range_edges) < self.limits.graph_edges:
                self.range_edges.append({
                    "source_sheet": source.alias,
                    "ref_kind": reference.kind,
                    "first": reference.first,
                    "last": reference.last,
                    "target_sheet": sheet.alias,
                    "target_cell": current,
                })
            if reference.kind == "cell":
                edge = ((source.alias, *reference.first), node)
                if len(self.vertices) + sum(v not in self.vertices for v in set(edge)) <= self.limits.graph_edges:
                    if self.insert(self.edges, edge, "cell_graph_budget"):
                        self.vertices.update(edge)
                else:
                    self.result.partial.add("cell_graph_budget")
            else:
                self.stats["unexpanded_refs"] += 1
        self.unresolved.update(parsed.reasons)
        self.stats["unresolved_formulas"] += bool(parsed.reasons)
        if self.reader.policy.architecture and sources and len(self.lineage) < 4000:
            self.lineage.append((sheet.alias, *current, tuple(sorted(sources)), parsed.operator,
                                 bool(parsed.reasons)))
        if (sources and len(set(references)) >= 2 and not parsed.reasons and parsed.operator
                and parsed.signature not in self.candidate_shapes
                and len(self.candidate_shapes) < min(500, self.limits.patterns)):
            self.candidate_shapes.add(parsed.signature)
            kind = "Variance" if parsed.operator == "difference" else "Ratio"
            self.candidate(f"{sheet.alias}/R{cell.row}C{cell.col}", kind, "formula_dependency")

    def resolve_symbol(self, reason, qualifier, token, current, point):
        if reason == "structured":
            return structured_ref(token, current, point, self.table_index)
        scope = self.sheets.get(qualifier.casefold()) if qualifier else current
        if scope is None or scope.alias not in self.sheet_vertices:
            return None
        key = (scope.alias, token.casefold())
        target = self.name_index.get(key, self.name_index.get((None, token.casefold())))
        if target is None:
            return None
        target = target.removeprefix("=")
        sheet = scope if key in self.name_index else None
        if match := QUAL.match(target):
            sheet = self.sheets.get(unquote_sheet(match[1]).casefold())
            target = target[match.end():]
        if sheet is None or not re.fullmatch(r"\$[A-Za-z]{1,3}\$[1-9]\d*(?::\$[A-Za-z]{1,3}\$[1-9]\d*)?", target):
            return None
        bounds = rectangle(target)
        return bounded_ref(sheet, *bounds) if bounds else None

    def insert(self, edges, edge, reason):
        if len(edges) < self.limits.graph_edges or edge in edges:
            edges.add(edge)
            return True
        self.result.partial.add(reason)
        return False

    def candidate(self, scope, kind, evidence):
        if len(self.candidates) < min(500, self.limits.patterns):
            self.candidates.append((scope, kind, evidence))
        else:
            self.result.partial.add("kpi_budget")
