"""OOXML relationships, privacy preflight, and sparse row reader."""
from collections import Counter, OrderedDict
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
import re
import sqlite3
from shutil import disk_usage
from tempfile import TemporaryDirectory

from .models import Cell, Row, Sheet
from .security import AuditError, relationship_part, resolve_target, validate_member

MAIN = (
    "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "http://purl.oclc.org/ooxml/spreadsheetml/main",
)
REL = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "http://purl.oclc.org/ooxml/officeDocument/relationships",
)
PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
DATA_MASHUP = "{http://schemas.microsoft.com/DataMashup}DataMashup"
CELL_REF = re.compile(r"\$?([A-Z]{1,3})\$?([1-9][0-9]{0,6})", re.I | re.ASCII)
NUMERIC = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d{1,4})?", re.ASCII)
MIME = {
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml": "workbook",
    "application/vnd.ms-excel.sheet.macroEnabled.main+xml": "workbook",
    **{f"application/vnd.openxmlformats-officedocument.spreadsheetml.{part}+xml": label
       for part, label in {
           "worksheet": "worksheets", "chartsheet": "chartsheets", "table": "tables",
           "styles": "styles", "pivotTable": "pivots", "pivotCacheDefinition": "pivot_caches",
           "pivotCacheRecords": "pivot_records", "externalLink": "external_workbooks",
           "connections": "connection_parts", "sharedStrings": "shared_strings",
           "calcChain": "calculation_chain", "queryTable": "query_tables",
       }.items()},
    "application/vnd.openxmlformats-officedocument.drawingml.chart+xml": "charts",
    "application/vnd.ms-office.vbaProject": "vba",
    "application/vnd.ms-excel.model+data": "data_model",
    "application/vnd.ms-excel.model+data+xml": "data_model",
    "application/vnd.ms-excel.queryTable+xml": "query_tables",
    "application/vnd.ms-powerquery.formula": "power_query",
    "application/vnd.ms-excel.customData+data": "power_query",
}
VISIBILITY = {"visible", "hidden", "veryHidden"}
MAX_ROW = 1_048_576
MAX_COL = 16_384
BOOK_FLAGS = {"lockStructure", "lockWindows", "lockRevision"}
SHEET_FLAGS = {"sheet", "objects", "scenarios"}
_UNSET = object()


def q(ns, key):
    return f"{{{ns}}}{key}"


def paths(ns, keys):
    return {tuple(q(ns, key) for key in path.split("/")) if path else () for path in keys}


def local(tag):
    return tag.rsplit("}", 1)[-1]


def relation_id(element):
    return next((element.get(q(ns, "id")) for ns in REL if q(ns, "id") in element.attrib), None)


def integer(value, lower=0, upper=2**31-1):
    if value is None or len(value) > 10 or not value.isascii() or not value.isdecimal():
        return None
    number = int(value)
    return number if lower <= number <= upper else None


def coord(text):
    if not text:
        return None
    n = len(text)
    i = 1 if text[0] == "$" else 0
    col = 0
    letters = 0
    while i < n:
        o = ord(text[i])
        if 65 <= o <= 90:
            col = col * 26 + (o - 64)
        elif 97 <= o <= 122:
            col = col * 26 + (o - 96)
        else:
            break
        letters += 1
        if letters > 3:
            return None
        i += 1
    if not letters or col > MAX_COL or i >= n:
        return None
    if text[i] == "$":
        i += 1
    if i >= n or text[i] < "1" or text[i] > "9":
        return None
    row_str = text[i:]
    if len(row_str) > 7 or not row_str.isascii() or not row_str.isdecimal():
        return None
    row = int(row_str)
    return (row, col) if row <= MAX_ROW else None


def rectangle(text):
    first, _, last = (text or "").partition(":")
    a, b = coord(first), coord(last or first)
    if a and b and a[0] <= b[0] and a[1] <= b[1]:
        return a[0], a[1], b[0], b[1]
    return None


def protection_active(attributes, flags):
    # OOXML defaults the lock flags to false. Unknown settings and any
    # password/verifier metadata are treated as restricted.
    return any(key not in flags or value not in ("0", "false") for key, value in attributes.items())


def hidden(attributes):
    return attributes.get("hidden", "0") not in ("0", "false")


@dataclass(frozen=True, slots=True)
class Relationship:
    kind: str
    target: str | None


@dataclass(frozen=True, slots=True)
class Table:
    first_row: int
    first_col: int
    last_row: int
    last_col: int
    headers: int
    totals: int
    connection: int | None
    labels: tuple[str, ...]
    name: str = ""


class Strings:
    """Memory cap with optional SQLite spill in the approved profile directory."""
    def __init__(self, limits, scratch, stack, result, scoped=False):
        self.limits = limits
        self.scratch = scratch
        self.stack = stack
        self.result = result
        self.scoped = scoped
        self.memory = []
        self.sparse = {} if scoped else None
        self.size = self.count = 0
        self.db = None
        self.pending = []
        self.pending_chars = 0
        self.cache = OrderedDict()
        self.available = True
        self.disk = 0

    def _spill_to_sqlite(self):
        if self.scratch is None:
            self.memory.clear()
            if self.sparse is not None:
                self.sparse.clear()
            self.available = False
            self.result.partial.add("shared_string_budget")
            return False
        if disk_usage(self.scratch).free < min(16 * 1024**2, self.limits.disk_bytes):
            raise AuditError("temp_storage", 5)
        dirname = self.stack.enter_context(TemporaryDirectory(dir=self.scratch, prefix=".strings-"))
        self.db = sqlite3.connect(Path(dirname) / "index.sqlite")
        self.stack.callback(self.db.close)
        self.db.execute("PRAGMA journal_mode=MEMORY")
        self.db.execute("PRAGMA temp_store=MEMORY")
        self.db.execute("PRAGMA cache_size=-2048")
        page = self.db.execute("PRAGMA page_size").fetchone()[0]
        self.db.execute(f"PRAGMA max_page_count={max(2, self.limits.disk_bytes // page)}")
        self.db.execute("CREATE TABLE strings (idx INTEGER PRIMARY KEY, value TEXT)")
        initial = self.sparse.items() if self.scoped else enumerate(self.memory)
        self.db.executemany("INSERT INTO strings VALUES (?, ?)", initial)
        self.memory.clear()
        if self.sparse is not None:
            self.sparse.clear()
        return True

    def add(self, value):
        self.size += 80 + 4 * len(value)
        if self.db is None and self.size > self.limits.strings_bytes:
            if not self._spill_to_sqlite():
                return
        if self.db is None:
            self.memory.append(value)
        else:
            self.pending.append((self.count, value))
            self.pending_chars += len(value)
            if len(self.pending) >= 512 or self.pending_chars >= 262144:
                self.flush()
        self.count += 1

    def add_at(self, idx, value):
        self.size += 80 + 4 * len(value)
        if self.db is None and self.size > self.limits.strings_bytes:
            if not self._spill_to_sqlite():
                return
        if self.db is None:
            self.sparse[idx] = value
        else:
            self.pending.append((idx, value))
            self.pending_chars += len(value)
            if len(self.pending) >= 512 or self.pending_chars >= 262144:
                self.flush()
        if idx >= self.count:
            self.count = idx + 1

    def finish(self):
        if self.db is not None:
            self.flush()
            self.db.commit()
            self.disk = (self.db.execute("PRAGMA page_count").fetchone()[0] *
                         self.db.execute("PRAGMA page_size").fetchone()[0])

    def flush(self):
        self.db.executemany("INSERT INTO strings VALUES (?, ?)", self.pending)
        self.pending.clear()
        self.pending_chars = 0

    def get(self, key):
        if not self.available or key is None or not 0 <= key < self.count:
            return None
        if self.db is None:
            return self.sparse.get(key) if self.scoped else self.memory[key]
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        row = self.db.execute("SELECT value FROM strings WHERE idx=?", (key,)).fetchone()
        if row is None:
            return None
        value = row[0]
        if len(value) <= 2048:
            self.cache[key] = value
            if len(self.cache) > 256:
                self.cache.popitem(last=False)
        return value


@lru_cache(maxsize=8192)
def _decode_int_date(date1904, days_int):
    origin = datetime(1904, 1, 1) if date1904 else datetime(1899, 12, 30)
    adj = days_int + (1 if (not date1904 and 0 < days_int < 60) else 0)
    return origin + timedelta(days=adj)


def decode_date_serial(date1904, value):
    if value < 0:
        return "date_serial", value
    if not date1904 and (0 <= value < 1 or 60 <= value < 61):
        return "date_fictitious", value
    if value == value.to_integral_value() and value <= 2_958_465:
        try:
            return "date", _decode_int_date(date1904, int(value))
        except (OverflowError, ValueError):
            return "date_serial", value
    origin = datetime(1904, 1, 1) if date1904 else datetime(1899, 12, 30)
    try:
        days = value + int(not date1904 and 0 < value < 60)
        micros = int((days * Decimal(86_400_000_000)).to_integral_value())
        return "date", origin + timedelta(microseconds=micros)
    except (OverflowError, ValueError):
        return "date_serial", value


def rich_text(element, namespace):
    direct = element.find(q(namespace, "t"))
    if direct is not None:
        return direct.text or ""
    return "".join(text.text or "" for run in element.findall(q(namespace, "r"))
                   if (text := run.find(q(namespace, "t"))) is not None)


def _format_sections(custom):
    sections, buf, in_quote, escaped = [], [], False, False
    for ch in custom:
        if escaped:
            buf.append(ch)
            escaped = False
        elif ch == "\\" and not in_quote:
            buf.append(ch)
            escaped = True
        elif ch == '"':
            buf.append(ch)
            in_quote = not in_quote
        elif ch == ";" and not in_quote:
            sections.append("".join(buf))
            buf.clear()
        else:
            buf.append(ch)
    sections.append("".join(buf))
    return sections[:3]


def number_kind(format_id, custom=None):
    if format_id in (9, 10):
        return "percent"
    if format_id in (5, 6, 7, 8, 42, 44):
        return "currency"
    if format_id in (*range(14, 23), *range(27, 37), *range(45, 48), *range(50, 59)):
        return "date_serial"
    if format_id == 49:
        return "identifier_format"
    if custom is None:
        return "unknown" if format_id >= 164 else "number"
    numeric_custom = ";".join(_format_sections(custom))
    literal_currency = re.search(r'"\s*[$€£¥₺₽]\s*"|\[\$[^]-]', numeric_custom)
    code = re.sub(r'"[^"]*"|\\.|_.|\*.', "", numeric_custom).lower()
    elapsed = re.search(r"\[[hms]+\]", code)
    code = re.sub(r"\[[^\]]*\]", "", code)
    if literal_currency or any(ch in code for ch in "$€£¥₺₽"):
        return "currency"
    if "%" in code:
        return "percent"
    if elapsed or re.search(r"[ymdhs]", code.replace("general", "")):
        return "date_serial"
    if "@" in code or re.fullmatch(r"0{2,}", code):
        return "identifier_format"
    if re.fullmatch(r"[0#?,.Ee+\-(); ]+|(?:[0#?,.Ee+\-() ]*|general)(?:;(?:[0#?,.Ee+\-() ]*|general))*", code) and any(
        section.strip() for section in code.split(";")
    ):
        return "number"
    return "unknown"


class _VisibleReferences:
    """Collect only references during validation. Commit after trailing protection checks."""
    rows, data, cells, values = ({q(ns, name)[1:] for ns in MAIN} for name in ("row", "sheetData", "c", "v"))

    def __init__(self):
        self.indices = bytearray()
        self.fallback = False

    def row(self, attrs):
        return not hidden(dict(zip(attrs[::2], attrs[1::2])))

    def cell(self, attrs):
        # Expat supplies alternating attribute names and values. Never match a value as a name.
        for pos in range(0, len(attrs), 2):
            if attrs[pos] == "t":
                return [] if attrs[pos + 1] == "s" else None

    def add(self, text):
        index = integer(text)
        if index is not None:
            if index >= 8_000_000:
                self.fallback = True
                return
            if index >= len(self.indices):
                self.indices.extend(bytes(index + 1 - len(self.indices)))
            self.indices[index] = 1


class WorkbookReader:
    def __init__(self, package, policy, result, stack: ExitStack):
        self.package = package
        self.policy = policy
        self.result = result
        self.stack = stack
        self.parts = {}
        self.sheets = []
        self.defined = []
        self.counts = Counter()
        self.workbook = None
        self.workbook_protected = False
        self.date1904 = False
        self.styles = []
        self.formats = []
        self.table_cache = {}
        self.strings = Strings(package.limits, policy.scratch, stack, result)
        self.strings_scoped_count = None
        self.scanned_rows = self.scanned_cells = self.budget_cells = 0
        self.read_limit = False
        self.connection_targets = {}

    def spreadsheet(self, part, root, retain=(), track=(), conditional=None, track_conditional=None):
        retained = set().union(*(paths(ns, retain) for ns in MAIN))
        tracked = set().union(*(paths(ns, track) for ns in MAIN))
        def qualify(filters):
            return {tuple(q(ns, segment) for segment in item.split("/")): method
                    for item, method in (filters or {}).items() for ns in MAIN}
        yield from self.package.records(part, {q(ns, root) for ns in MAIN}, retained, tracked,
                                        qualify(conditional), qualify(track_conditional))

    def content_types(self):
        known, defaults = {}, {}
        for path, e in self.package.records(
            "[Content_Types].xml", {q(CT, "Types")}, track=paths(CT, ("Override", "Default"))
        ):
            kind = MIME.get(e.get("ContentType", ""), "other")
            if local(path[-1]) == "Override":
                raw = e.get("PartName", "")
                if not raw.startswith("/"):
                    raise AuditError("relationship_path")
                key = resolve_target("", raw)
                if key in known or len(known) >= self.package.limits.entries:
                    raise AuditError("content_type")
                known[key] = kind
            else:
                extension = e.get("Extension", "").casefold()
                if extension in defaults or len(defaults) >= 256:
                    raise AuditError("content_type")
                defaults[extension] = kind
        for name in self.package.members:
            kind = known.get(name, defaults.get(name.rpartition(".")[2].casefold(), "other"))
            folded = name.casefold()
            if kind == "other":
                if folded.endswith("/vbaproject.bin"):
                    kind = "vba"
                elif folded.endswith("/item.data") and "/model/" in folded:
                    kind = "data_model"
                elif "/customdata/" in folded and folded.endswith(".data"):
                    kind = "power_query"
            self.parts[name] = kind
        self.counts.update(self.parts.values())

    def relationships(self, owner):
        part = relationship_part(owner) if owner else "_rels/.rels"
        rels = {}
        if part not in self.package.members:
            return rels
        for _, e in self.package.records(part, {q(PKG_REL, "Relationships")},
                                          track=paths(PKG_REL, ("Relationship",))):
            key = e.get("Id", "")
            if not key or len(key) > 128 or key in rels or len(rels) >= self.package.limits.entries:
                raise AuditError("relationship_id")
            raw_type = e.get("Type", "")
            kind = next((raw_type[len(ns) + 1:] for ns in REL if raw_type.startswith(ns + "/")), "")
            if not kind and raw_type == "http://schemas.microsoft.com/office/2006/relationships/vbaProject":
                kind = "vbaProject"
            mode = e.get("TargetMode", "Internal")
            if mode not in ("Internal", "External"):
                raise AuditError("relationship_path")
            target = None if mode == "External" else resolve_target(owner, e.get("Target", ""))
            rels[key] = Relationship(kind, target)
        return rels

    def load_metadata(self, *, defer_names=False):
        """Parse workbook inventory and styles, deferring scoped names without opening worksheets or sharedStrings."""
        self.content_types()
        root_rels = self.relationships("")
        roots = [r.target for r in root_rels.values() if r.kind == "officeDocument"]
        if len(roots) != 1 or self.parts.get(roots[0]) != "workbook":
            raise AuditError("unsupported_workbook", 2)
        self.workbook = roots[0]
        self.workbook_rels = self.relationships(self.workbook)
        tracked = ("sheets/sheet", "definedNames/definedName", "workbookProtection", "workbookPr",
                   "pivotCaches/pivotCache", "externalReferences/externalReference")
        seen_names = set()
        seen_parts = set()
        raw_defined = []
        for path, e in self.spreadsheet(self.workbook, "workbook", track=tracked):
            key = local(path[-1])
            if key == "sheet":
                if len(self.sheets) >= self.package.limits.entries:
                    raise AuditError("directory_limit")
                name = e.get("name", "")
                if not 1 <= len(name) <= 31 or name.casefold() in seen_names:
                    raise AuditError("sheet_metadata", 2)
                seen_names.add(name.casefold())
                rel = self.workbook_rels.get(relation_id(e), Relationship("", None))
                if rel.target in seen_parts:
                    raise AuditError("sheet_metadata", 2)
                if rel.target is not None:
                    seen_parts.add(rel.target)
                state = e.get("state", "visible")
                self.sheets.append(Sheet(f"S{len(self.sheets)+1:03}", name, rel.target,
                                         state if state in VISIBILITY else "unknown",
                                         kind=rel.kind if rel.kind in ("worksheet", "chartsheet") else "other"))
            elif key == "workbookProtection":
                self.workbook_protected |= protection_active(e.attrib, BOOK_FLAGS)
            elif key == "workbookPr":
                self.date1904 = e.get("date1904") in ("1", "true")
            elif key == "definedName":
                self.counts["defined_names"] += 1
            elif key == "pivotCache":
                self.counts["pivot_cache_refs"] += 1
            else:
                self.counts["external_refs"] += 1
        if not self.sheets:
            raise AuditError("sheet_metadata", 2)
        if not self.workbook_protected:
            custom_xml = sorted({r.target for r in (*root_rels.values(), *self.workbook_rels.values())
                                 if r.kind == "customXml" and self.parts.get(r.target) == "other"
                                 and r.target.casefold().endswith(".xml")})
            if len(custom_xml) > 32:
                self.result.partial.add("custom_xml_budget")
            self.counts["power_query"] += sum(self.package.root_tag(part) == DATA_MASHUP
                                             for part in custom_xml[:32])
        if not defer_names:
            self.load_names()
        if self.policy.structure and not self.workbook_protected:
            for sheet in self.sheets:
                if sheet.visibility == "visible" and sheet.kind == "worksheet":
                    if self.parts.get(sheet.part) != "worksheets":
                        self.result.partial.add("worksheet_unavailable")
                        sheet.protected = True
            self.load_styles()

    def load(self):
        self.content_types()
        root_rels = self.relationships("")
        roots = [r.target for r in root_rels.values() if r.kind == "officeDocument"]
        if len(roots) != 1 or self.parts.get(roots[0]) != "workbook":
            raise AuditError("unsupported_workbook", 2)
        self.workbook = roots[0]
        self.workbook_rels = self.relationships(self.workbook)
        tracked = ("sheets/sheet", "definedNames/definedName", "workbookProtection", "workbookPr",
                   "pivotCaches/pivotCache", "externalReferences/externalReference")
        seen_names = set()
        seen_parts = set()
        for path, e in self.spreadsheet(self.workbook, "workbook", track=tracked):
            key = local(path[-1])
            if key == "sheet":
                if len(self.sheets) >= self.package.limits.entries:
                    raise AuditError("directory_limit")
                name = e.get("name", "")
                if not 1 <= len(name) <= 31 or name.casefold() in seen_names:
                    raise AuditError("sheet_metadata", 2)
                seen_names.add(name.casefold())
                rel = self.workbook_rels.get(relation_id(e), Relationship("", None))
                if rel.target in seen_parts:
                    raise AuditError("sheet_metadata", 2)
                if rel.target is not None:
                    seen_parts.add(rel.target)
                state = e.get("state", "visible")
                self.sheets.append(Sheet(f"S{len(self.sheets)+1:03}", name, rel.target,
                                         state if state in VISIBILITY else "unknown",
                                         kind=rel.kind if rel.kind in ("worksheet", "chartsheet") else "other"))
            elif key == "workbookProtection":
                self.workbook_protected |= protection_active(e.attrib, BOOK_FLAGS)
            elif key == "workbookPr":
                self.date1904 = e.get("date1904") in ("1", "true")
            elif key == "definedName":
                self.counts["defined_names"] += 1
            elif key == "pivotCache":
                self.counts["pivot_cache_refs"] += 1
            else:
                self.counts["external_refs"] += 1
        if not self.sheets:
            raise AuditError("sheet_metadata", 2)
        if not self.workbook_protected:
            custom_xml = sorted({r.target for r in (*root_rels.values(), *self.workbook_rels.values())
                                 if r.kind == "customXml" and self.parts.get(r.target) == "other"
                                 and r.target.casefold().endswith(".xml")})
            if len(custom_xml) > 32:
                self.result.partial.add("custom_xml_budget")
            self.counts["power_query"] += sum(self.package.root_tag(part) == DATA_MASHUP
                                             for part in custom_xml[:32])
        if not self.policy.structure or self.workbook_protected:
            return
        self._authorize()

    def _authorize(self, resume=False, requested=None):
        """Validate a first batch, or finish the pending parts on a private reader."""
        scoped = getattr(self.package, "desktop", False) and self.linked("sharedStrings", "shared_strings")
        remaining = self.pending_parts if resume else None
        if not resume:
            self._visible_indices = bytearray() if scoped else None
        self.pending_parts = set()
        priority = "*" if resume else getattr(self.package, "priority_sheet", "*")
        staged = False
        if not resume and getattr(self.package, "adaptive", False) and priority != "*":
            from .explorer.admission import choose_first, progressive, windows_headroom
            candidates = [(s.name, self.package.members[s.part].file_size) for s in self.sheets
                          if s.visibility == "visible" and s.kind == "worksheet"
                          and self.parts.get(s.part) == "worksheets" and s.part in self.package.members]
            notify = getattr(self.package, "metadata_ready", None)
            if notify:
                notify(tuple(name for name, _ in candidates))
            staged = progressive(candidates, windows_headroom())
            priority = choose_first(candidates, priority) if staged else "*"
        validated_large = False
        for sheet in self.sheets:
            if sheet.visibility != "visible" or sheet.kind != "worksheet":
                continue
            if self.parts.get(sheet.part) != "worksheets":
                self.result.partial.add("worksheet_unavailable")
                sheet.protected = True
                continue
            if resume:
                if sheet.part not in remaining:
                    continue
                if requested is not None and sheet.name != requested:
                    sheet.protected = True
                    self.pending_parts.add(sheet.part)
                    self.result.partial.add("pending_validation")
                    continue
                sheet.protected = False
            if priority != "*" and (staged or self.package.members[sheet.part].file_size > 64 * 1024**2):
                if (priority and sheet.name != priority) or (not priority and validated_large):
                    self.pending_parts.add(sheet.part)
                    sheet.protected = True  # fail closed until a selected validation pass completes
                    self.result.partial.add("pending_validation")
                    continue
                validated_large = True
            refs = _VisibleReferences() if self._visible_indices is not None else None
            self.package.string_scope = refs
            tracked = ("sheetProtection", "dimension", "tableParts/tablePart")
            filters = {}
            if self.policy.restricted_cells:
                tracked += ("cols/col", "sheetData/row")
                filters = {"sheetData/row": hidden, "cols/col": hidden}
            if self.policy.architecture:
                tracked += ("mergeCells/mergeCell",)
            tracked += ("conditionalFormatting", "dataValidations/dataValidation")
            if not hasattr(self, "sheet_rules"):
                self.sheet_rules = {}
            rules = self.sheet_rules[sheet.part] = []
            for path, e in self.spreadsheet(sheet.part, "worksheet", track=tracked,
                                            track_conditional=filters):
                key = local(path[-1])
                if key == "sheetProtection" and protection_active(e.attrib, SHEET_FLAGS):
                    sheet.protected = True
                    sheet.dimension = None
                    sheet.table_ids.clear()
                    break
                if key in ("conditionalFormatting", "dataValidation"):
                    if len(rules) < 256:
                        e.attrib = {k: e.get(k, "")[:128] for k in ("sqref", "type")}
                        rules.append((path, e))
                    else:
                        self.result.partial.add("rule_budget")
                    continue
                if key == "dimension":
                    sheet.dimension = e.get("ref")
                elif key == "sheetProtection":
                    continue
                elif key == "row":
                    sheet.hidden_rows = True
                elif key == "col":
                    lo, hi = integer(e.get("min"), 1, MAX_COL), integer(e.get("max"), 1, MAX_COL)
                    if lo is None or hi is None or lo > hi or len(sheet.hidden_columns) >= 2048:
                        sheet.protected = True
                        self.result.partial.add("hidden_scope")
                        break
                    sheet.hidden_columns.append((lo, hi))
                elif key == "mergeCell":
                    bounds = rectangle(e.get("ref"))
                    if bounds is None or len(sheet.merges) >= 2048:
                        sheet.merge_limit = True
                    else:
                        sheet.merges.append(bounds)
                elif len(sheet.table_ids) < self.package.limits.regions:
                    ref = relation_id(e)
                    if ref and len(ref) <= 128 and ref not in sheet.table_ids:
                        sheet.table_ids.append(ref)
                    else:
                        self.result.partial.add("table_unavailable")
                else:
                    self.result.partial.add("region_budget")
            self.package.string_scope = None
            if refs is not None and not sheet.protected:
                if sheet.hidden_columns or refs.fallback:
                    self._visible_indices = None
                else:
                    buf = self._visible_indices
                    if len(buf) < len(refs.indices):
                        buf.extend(bytes(len(refs.indices)-len(buf)))
                    for i, used in enumerate(refs.indices):
                        if used:
                            buf[i] = 1
        self.load_names()
        if not resume:
            self.load_styles()
        if self.policy.values:
            self.load_strings()

    def load_names(self):
        if not self.counts["defined_names"]:
            return
        for _, element in self.spreadsheet(self.workbook, "workbook", retain=("definedNames/definedName",)):
            scope = element.get("localSheetId")
            if scope is not None:
                index = integer(scope, 0, len(self.sheets)-1)
                if index is None or not self.accessible(self.sheets[index]):
                    continue
            if element.get("hidden", "0") not in ("0", "false"):
                continue
            if len(self.defined) >= self.package.limits.patterns:
                self.result.partial.add("defined_name_budget")
                break
            name, target = element.get("name", ""), element.text or ""
            if 0 < len(name) <= 256 and 0 < len(target) <= 256:
                self.defined.append((name, scope, target))

    def linked(self, kind, mime):
        return [r.target for r in self.workbook_rels.values()
                if r.kind == kind and self.parts.get(r.target) == mime]

    def load_styles(self):
        parts = self.linked("styles", "styles")
        if not parts:
            return
        if len(parts) != 1:
            raise AuditError("relationship_id")
        custom = {}
        for path, e in self.spreadsheet(parts[0], "styleSheet",
                                         track=("numFmts/numFmt", "cellXfs/xf")):
            if local(path[-1]) == "numFmt":
                fmt_id = integer(e.get("numFmtId"))
                if fmt_id is None or len(custom) >= 4096:
                    raise AuditError("style_budget")
                raw_code = e.get("formatCode", "")
                if self.policy.architecture and len(raw_code) > 1024:
                    raise AuditError("style_budget")
                custom[fmt_id] = raw_code[:1024]
            else:
                if len(self.styles) >= 65_536:
                    raise AuditError("style_budget")
                fmt_id = integer(e.get("numFmtId", "0"))
                self.styles.append(number_kind(fmt_id, custom.get(fmt_id)) if fmt_id is not None else "unknown")
                self.formats.append((fmt_id, custom.get(fmt_id)))
        self.counts["cell_styles"] = len(self.styles)

    def _collect_visible_string_indices(self):
        """Scan only visible, unprotected sheets/rows/columns to whitelist shared string indices."""
        allowed = set()
        seen_cells = 0
        tags_by_ns = {}
        for sheet in self.sheets:
            if not self.accessible(sheet):
                continue
            hidden_cols = {c for lo, hi in sheet.hidden_columns for c in range(lo, hi + 1)}
            last = 0
            for path, e in self.spreadsheet(
                sheet.part, "worksheet", retain=("sheetData/row",),
                conditional={"sheetData/row": lambda attrs: not hidden(attrs)},
            ):
                row = integer(e.get("r"), 1, MAX_ROW) if "r" in e.attrib else last + 1
                if row is None or not last < row <= MAX_ROW:
                    raise AuditError("row_order", 2)
                last = row
                if hidden(e.attrib):
                    continue
                ns = path[-1][1:].split("}", 1)[0]
                tags = tags_by_ns.get(ns)
                if tags is None:
                    tags = (q(ns, "c"), q(ns, "v"))
                    tags_by_ns[ns] = tags
                c_tag, v_tag = tags
                previous = 0
                for child in e:
                    if child.tag != c_tag:
                        continue
                    if seen_cells >= self.package.limits.cells:
                        return None
                    location = coord(child.get("r")) if "r" in child.attrib else (row, previous + 1)
                    if not location or location[0] != row or not previous < location[1] <= MAX_COL:
                        raise AuditError("cell_order", 2)
                    previous = location[1]
                    seen_cells += 1
                    if previous not in hidden_cols and child.get("t") == "s":
                        v = child.find(v_tag)
                        if v is not None and v.text is not None:
                            idx = integer(v.text)
                            if idx is not None:
                                allowed.add(idx)
        return allowed

    def load_strings(self):
        parts = self.linked("sharedStrings", "shared_strings")
        if not parts:
            return
        if len(parts) != 1:
            raise AuditError("relationship_id")
        restricted_pool = any(
            s.protected or s.visibility != "visible" or s.kind not in ("worksheet", "chartsheet")
            or s.hidden_rows or s.hidden_columns
            for s in self.sheets
        )
        if restricted_pool and not self.policy.allow_visible_shared_strings:
            self.strings.available = False
            self.result.partial.add("shared_strings_restricted")
            return
        try:
            if restricted_pool:
                mask = getattr(self, "_visible_indices", None)
                allowed = self._collect_visible_string_indices() if mask is None else ()
                if allowed is None:
                    self.strings.available = False
                    self.result.partial.add("shared_strings_restricted")
                    return
                self.strings = Strings(self.package.limits, self.policy.scratch, self.stack, self.result, scoped=True)
                si_counter = -1
                accepted = []

                def allow_si(_attrs):
                    nonlocal si_counter
                    si_counter += 1
                    if (si_counter in allowed if mask is None else si_counter < len(mask) and mask[si_counter]):
                        accepted.append(si_counter)
                        return True
                    return False

                pos = 0
                for path, e in self.spreadsheet(parts[0], "sst", retain=("si",), conditional={"si": allow_si}):
                    idx = accepted[pos]
                    pos += 1
                    self.strings.add_at(idx, rich_text(e, path[-1][1:].split("}", 1)[0]))
                    if not self.strings.available:
                        break
                self.strings.finish()
                self.strings_scoped_count = len(allowed) if mask is None else mask.count(1)
                self.result.partial.add("shared_strings_scoped_visible_only")
            else:
                for path, e in self.spreadsheet(parts[0], "sst", retain=("si",)):
                    self.strings.add(rich_text(e, path[-1][1:].split("}", 1)[0]))
                    if not self.strings.available:
                        break
                self.strings.finish()
        except (OSError, sqlite3.Error):
            raise AuditError("temp_storage", 5) from None

    def accessible(self, sheet):
        return (self.policy.structure and not self.workbook_protected and not sheet.protected
                and sheet.visibility == "visible" and sheet.kind == "worksheet")

    def tables(self, sheet):
        if sheet.alias not in self.table_cache:
            self.table_cache[sheet.alias] = self._tables(sheet)
        return self.table_cache[sheet.alias]

    def _tables(self, sheet):
        if not self.accessible(sheet) or not sheet.table_ids:
            return []
        tables = []
        rels = self.relationships(sheet.part)
        for key in sheet.table_ids:
            rel = rels.get(key)
            if rel is None or rel.kind != "table" or self.parts.get(rel.target) != "tables":
                self.result.partial.add("table_unavailable")
                continue
            region = None
            labels = []
            name = ""
            for path, e in self.spreadsheet(rel.target, "table", track=("", "tableColumns/tableColumn")):
                if path:
                    if len(labels) < self.package.limits.columns:
                        label = e.get("name", "")
                        if len(label) > 255:
                            self.result.partial.add("table_unavailable")
                        labels.append(label[:255])
                else:
                    name = e.get("displayName", e.get("name", ""))[:255]
                    bounds = rectangle(e.get("ref"))
                    headers = integer(e.get("headerRowCount", "1"), 0, 1)
                    totals = integer(e.get("totalsRowCount", "0"), 0, 1)
                    if bounds and headers is not None and totals is not None and headers + totals <= bounds[2]-bounds[0]+1:
                        region = (*bounds, headers, totals, integer(e.get("connectionId")))
            if region:
                tables.append(Table(*region, tuple(labels), name))
            else:
                self.result.partial.add("table_unavailable")
        return tables

    def rows(self, sheet, counts=None):
        if not self.accessible(sheet) or self.read_limit:
            return
        counts = Counter() if counts is None else counts
        tracked = ("mergeCells/mergeCell", "conditionalFormatting", "dataValidations/dataValidation",
                   "drawing", "pivotTableParts/pivotTablePart", "tableParts/tablePart")
        filters = {}
        hidden_cols = set()
        if self.policy.restricted_cells:
            tracked += ("sheetData/row",)
            filters["sheetData/row"] = lambda attrs: not hidden(attrs)
            hidden_cols = {c for lo, hi in sheet.hidden_columns for c in range(lo, hi+1)}
        last = 0
        progress_at = (self.budget_cells//500_000+1)*500_000
        tags_by_ns = {}
        for path, e in self.spreadsheet(sheet.part, "worksheet", retain=("sheetData/row",),
                                        track=tracked, conditional=filters):
            key = local(path[-1])
            if key != "row":
                counts[key] += 1
                continue
            row = integer(e.get("r"), 1, MAX_ROW) if "r" in e.attrib else last + 1
            if row is None or not last < row <= MAX_ROW:
                raise AuditError("row_order", 2)
            last = row
            if filters and hidden(e.attrib):
                yield Row(sheet.alias, row, (), True)
                continue
            ns = path[-1][1:].split("}", 1)[0]
            tags = tags_by_ns.get(ns)
            if tags is None:
                tags = (q(ns, "c"), q(ns, "f"), q(ns, "v"), q(ns, "is"))
                tags_by_ns[ns] = tags
            c_tag, f_tag, v_tag, is_tag = tags
            cells = []
            previous = 0
            for child in e:
                if child.tag != c_tag:
                    continue
                if self.budget_cells >= self.package.limits.cells:
                    self.read_limit = True
                    self.result.partial.add("cell_budget")
                    break
                location = coord(child.get("r")) if "r" in child.attrib else (row, previous+1)
                if not location or location[0] != row or not previous < location[1] <= MAX_COL:
                    raise AuditError("cell_order", 2)
                previous = location[1]
                self.budget_cells += 1
                if previous not in hidden_cols:
                    cells.append(self.cell(ns, child, row, previous, f_tag, v_tag, is_tag))
                    self.scanned_cells += 1
            self.scanned_rows += 1
            if self.policy.progress and self.budget_cells >= progress_at:
                self.policy.progress(self.scanned_cells)
                progress_at += 500_000
            yield Row(sheet.alias, row, tuple(cells))
            if self.read_limit:
                return

    def cell(self, ns, element, row, col, f_tag=None, v_tag=None, is_tag=None):
        if f_tag is None:
            f_tag, v_tag, is_tag = q(ns, "f"), q(ns, "v"), q(ns, "is")
        f = v = inline = None
        for sub in element:
            t = sub.tag
            if t == f_tag and f is None:
                f = sub
            elif t == v_tag and v is None:
                v = sub
            elif t == is_tag and inline is None:
                inline = sub
        raw = v.text if v is not None else None
        source_type = element.get("t", "n")
        meta = (f.text or "", f.get("t", "normal"), f.get("si"), f.get("ref"),
                v is not None and (raw is not None or source_type == "str")) if f is not None else (
                    None, None, None, None, False)
        if not self.policy.values:
            return Cell(row, col, "unread", None, None, *meta)
        raw_s = element.get("s")
        style = 0 if raw_s is None or raw_s == "0" else integer(raw_s)
        kind, value = self.value(ns, element, raw, v is not None, inline, source_type, style)
        if not self.policy.architecture:
            return Cell(row, col, kind, value, raw if source_type == "n" else None, *meta)
        fmt_id, code = (self.formats[style] if style is not None and style < len(self.formats) else
                        (0, None) if style == 0 and not self.formats else (None, None))
        return Cell(row, col, kind, value, raw if source_type == "n" else None, *meta,
                    source_type, (raw or "") if v is not None else None, style, fmt_id, code,
                    tuple(sorted(f.attrib.items())) if f is not None else ())

    def value(self, ns, element, raw, value_present, inline=None, source=None, style=_UNSET):
        if source is None:
            source = element.get("t", "n")
        if source == "inlineStr":
            if inline is None:
                inline = element.find(q(ns, "is"))
            return ("text", rich_text(inline, ns)) if inline is not None else ("blank", None)
        if source == "str" and value_present:
            return "text", raw or ""
        if raw is None:
            return "blank", None
        if source == "s":
            text = self.strings.get(integer(raw))
            return ("text", text) if text is not None else ("unavailable", None)
        if source == "b":
            return ("boolean", raw == "1") if raw in ("0", "1") else ("unsupported", None)
        if source == "e":
            return "error", raw
        if source == "d":
            try:
                return "date", datetime.fromisoformat(raw)
            except ValueError:
                return "unsupported", None
        if source != "n" or len(raw) > 128 or not NUMERIC.fullmatch(raw):
            return "unsupported", None
        try:
            value = Decimal(raw)
        except InvalidOperation:
            return "unsupported", None
        if not value.is_finite() or abs(value.adjusted()) > 308:
            return "unsupported", None
        if style is _UNSET:
            raw_s = element.get("s")
            style = 0 if raw_s is None or raw_s == "0" else integer(raw_s)
        if style == 0 and not self.styles:
            kind = "number"
        else:
            kind = self.styles[style] if style is not None and style < len(self.styles) else "unknown"
        if kind != "date_serial":
            return kind, value
        return decode_date_serial(self.date1904, value)
