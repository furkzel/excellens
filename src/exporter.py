"""Opt-in canonical SQLite extraction and full row-by-row verification."""
from collections import Counter
from contextlib import ExitStack, closing
from datetime import datetime
from decimal import Decimal, InvalidOperation, localcontext
from hashlib import sha256
from pathlib import Path
from shutil import disk_usage
import json
import re
import sqlite3
import unicodedata

from .extractor import WorkbookReader, decode_date_serial
from .intelligence import DEFAULT_LEXICON, FORMULA_OR_UNKNOWN, tokens
from .models import AnalysisResult
from .security import AuditError, Package, local_path

SCHEMA = 1
REGION_ID = re.compile(r"S[0-9]{3,5}/T[0-9]{3,5}")
COLUMN_ID = re.compile(r"C[0-9]{3,5}")
UNSUPPORTED_EXPORT = FORMULA_OR_UNKNOWN | {"unread"}
INT64_SUM_BOUND = 9_000_000_000_000_000_000
SQL_RESERVED = {
    "select", "from", "where", "group", "order", "by", "join", "on", "as", "table", "view",
    "index", "create", "drop", "insert", "update", "delete", "null", "not", "and", "or",
    "in", "is", "primary", "key", "foreign", "check", "default", "unique", "distinct",
    "union", "all", "having", "limit", "offset", "case", "when", "then", "else", "end",
    "values", "into", "set", "with", "text", "integer", "real", "blob", "numeric",
}


def quote_ident(name):
    if not isinstance(name, str) or not name or "\x00" in name:
        raise AuditError("invalid_plan_mapping")
    return '"' + name.replace('"', '""') + '"'


def safe_sql_name(raw, used, fallback):
    text = (raw or "").replace("ı", "i").replace("İ", "i")
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", text)
    folded = unicodedata.normalize("NFKD", text)
    ascii_text = "".join(ch for ch in folded if not unicodedata.combining(ch)).lower()
    slug = re.sub(r"[^a-z0-9]+", "_", ascii_text).strip("_")
    if not slug:
        slug = fallback
    if slug[0].isdigit() or slug in SQL_RESERVED or slug.startswith("_"):
        slug = f"c_{slug}"
    slug = slug[:56]
    candidate = slug
    suffix = 2
    while candidate in used:
        candidate = f"{slug[:50]}_{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def json_file(path, value):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def strict_json(path, code):
    local_path(path)

    def object_hook(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError
            result[key] = value
        return result

    def invalid_literal(_):
        raise ValueError

    try:
        with path.open("rb") as stream:
            data = stream.read(512*1024+1)
        if len(data) > 512*1024:
            raise ValueError
        return json.loads(data, object_pairs_hook=object_hook, parse_constant=invalid_literal)
    except (OSError, UnicodeError, ValueError, RecursionError):
        raise AuditError(code, 2) from None


def read_lexicon(path):
    data = strict_json(path, "invalid_terminology")
    if not isinstance(data, dict) or any(
        key not in DEFAULT_LEXICON or not isinstance(values, list) or len(values) > 80
        or any(not isinstance(value, str) or not 1 <= len(value) <= 80 for value in values)
        for key, values in data.items()
    ):
        raise AuditError("invalid_terminology", 2)
    return data


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def plan_document(result, source_hash):
    regions = [r for r in result.regions if r.resolved and r.rows]
    return {"schema": SCHEMA, "source_sha256": source_hash, "report_policy": result.report_policy,
            "approved": False, "regions": [r.geometry() for r in regions],
            "internal_names": result.aliases if result.report_policy == "internal" else {},
            "operations": result.proposals[:180]}


def approved_operations(path, result, source_hash, selected):
    incoming = strict_json(path, "invalid_plan")
    expected = plan_document(result, source_hash)
    if (not isinstance(incoming, dict) or set(incoming) != set(expected)
            or type(incoming["schema"]) is not int or incoming["schema"] != SCHEMA
            or incoming["report_policy"] != expected["report_policy"]
            or type(incoming["approved"]) is not bool
            or not isinstance(incoming["operations"], list) or len(incoming["operations"]) > 180):
        raise AuditError("invalid_plan", 2)
    if incoming["source_sha256"] != source_hash:
        raise AuditError("stale_plan")
    for key in ("regions", "internal_names"):
        if json.dumps(incoming[key], sort_keys=True) != json.dumps(expected[key], sort_keys=True):
            raise AuditError("invalid_plan_mapping")
    allowed = {compact(op) for op in expected["operations"]}
    used, approved = set(), []
    for operation in incoming["operations"]:
        if not isinstance(operation, dict) or type(operation.get("approved")) is not bool:
            raise AuditError("invalid_plan", 2)
        idea = dict(operation, approved=False)
        # Sorting is independent of user JSON key order and retains strict typed values.
        slug = json.dumps(idea, ensure_ascii=False, sort_keys=True)
        normal = next((item for item in expected["operations"] if item == idea), None)
        if normal is None or compact(normal) not in allowed or slug in used:
            raise AuditError("invalid_plan_operation")
        used.add(slug)
        if operation["approved"]:
            if any(region not in selected for region in normal["regions"]):
                raise AuditError("invalid_plan_mapping")
            approved.append(normal)
    if not incoming["approved"] or not approved:
        raise AuditError("plan_approval", 2)
    touched = set()
    for operation in approved:
        if touched.intersection(operation["regions"]):
            raise AuditError("conflicting_operations")
        touched.update(operation["regions"])
    return approved


def table_name(alias):
    if not REGION_ID.fullmatch(alias):
        raise AuditError("invalid_plan_mapping")
    return alias.replace("/", "_")


def canonical(cell, first_col, enabled):
    if cell.kind in UNSUPPORTED_EXPORT or cell.format_id is None:
        raise AuditError("unresolved_export_value")
    if cell.formula is not None and not enabled:
        raise AuditError("formula_export_permission", 2)
    value = (cell.value if cell.kind == "text" else cell.source_value)
    if cell.kind == "blank":
        value = None
    return [cell.col-first_col+1, cell.kind, value, cell.source_type, cell.source_value,
            cell.style, cell.format_id, cell.format_code, cell.formula, cell.cached,
            cell.formula_options]


def region_records(reader, selected, enabled):
    for sheet in reader.sheets:
        regions = [region for region in selected if region.sheet == sheet.alias]
        if not regions:
            continue
        if not reader.accessible(sheet):
            raise AuditError("incomplete_export", details=(f"{sheet.alias}:sheet_inaccessible",))
        positions = {region.alias: region.first for region in regions}
        for row in reader.rows(sheet):
            if reader.read_limit:
                raise AuditError("incomplete_export", details=("cell_budget",))
            for region in regions:
                if row.restricted and region.header <= row.number <= region.last:
                    raise AuditError("incomplete_export", details=(f"{region.alias}:hidden_row_in_region",))
                expected = positions[region.alias]
                while expected < row.number and expected <= region.last:
                    yield region.alias, expected, 0, "[]"
                    expected += 1
                if expected == row.number and expected <= region.last:
                    values = [canonical(cell, region.left, enabled) for cell in row.cells
                              if region.left <= cell.col <= region.right]
                    yield region.alias, expected, 1, compact(values)
                    expected += 1
                positions[region.alias] = expected
        if reader.read_limit:
            raise AuditError("incomplete_export", details=("cell_budget",))
        for region in regions:
            for expected in range(positions[region.alias], region.last+1):
                yield region.alias, expected, 0, "[]"


def connect_output(path, limits):
    if path.exists() or disk_usage(path.parent).free < min(32*1024**2, limits.export_bytes):
        raise AuditError("export_storage", 5)
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA journal_mode=OFF")
        connection.execute("PRAGMA temp_store=MEMORY")
        connection.execute("PRAGMA cache_size=-4096")
        connection.execute("PRAGMA trusted_schema=OFF")
        page = connection.execute("PRAGMA page_size").fetchone()[0]
        if limits.export_bytes < page * 2:
            raise AuditError("export_storage", 5)
        connection.execute(f"PRAGMA max_page_count={limits.export_bytes//page}")
        return connection
    except BaseException:
        connection.close()
        raise


def write_extracted(connection, rows, selected, limits):
    commands = {}
    for region in selected:
        name = table_name(region.alias)
        connection.execute(f'CREATE TABLE "{name}" (source_row INTEGER PRIMARY KEY, '
                           'row_present INTEGER NOT NULL CHECK(row_present IN (0,1)), cells TEXT NOT NULL)')
        commands[region.alias] = f'INSERT INTO "{name}" VALUES (?,?,?)'
    batch = {}
    chars = length = 0
    with connection:
        for alias, row, present, payload in rows:
            batch.setdefault(alias, []).append((row, present, payload))
            length += 1
            chars += len(payload)
            if length >= 512 or chars >= 524288:
                for item, records in batch.items():
                    connection.executemany(commands[item], records)
                batch.clear()
                length = chars = 0
        for item, records in batch.items():
            connection.executemany(commands[item], records)


class Ledger:
    def __init__(self, region):
        self.count = Counter()
        self.values = Counter()
        self.blank = Counter()
        self.formulas = Counter()
        self.fmt = {}
        self.sums = {}
        self.units = {i+1 for i, header in enumerate(region.labels)
                      if tokens(header) & tokens("currency unit birim doviz devise")}
        self.unit_values = {key:set() for key in self.units}
        self.quantitative = {
            i+1 for i, label in enumerate(region.labels)
            if tokens(label) & tokens("amount actual budget tutar miktar quantity balance value revenue variance")
            and not tokens(label) & tokens("id identity code kod tarih date eur usd currency para")
        }

    def observe(self, payload):
        for column, kind, value, raw_type, raw, style, fmt, code, formula, cache, options in json.loads(payload):
            self.count[column] += 1
            self.blank[column] += kind == "blank"
            self.values[column] += kind != "blank"
            self.formulas["stored_formulas"] += formula is not None
            self.formulas["missing_cache"] += formula is not None and not cache
            if column in self.units and kind != "blank" and len(self.unit_values[column]) < 2:
                self.unit_values[column].add((kind, value))
            if column in self.quantitative:
                if formula is not None:
                    self.fmt.setdefault(column, set()).add(("formula", None, None))
                elif kind != "blank":
                    self.fmt.setdefault(column, set()).add((kind, fmt, code))
                    if kind == "number":
                        self.sums[column] = self.sums.get(column, Decimal(0)) + Decimal(raw)

    def summary(self, region):
        unit_stable = all(len(self.unit_values[column])==1 and self.values[column]==region.rows
                          for column in self.units)
        return {"rows": region.rows, "columns": region.width,
                "explicit_cells": sum(self.count.values()), "formula_cache": dict(self.formulas),
                "columns_reconciled": [
                    {"column": f"C{index:03}", "nonnull": self.values[index],
                     "blank": self.blank[index], "absent": region.rows-self.count[index],
                     "exact_decimal_total": str(self.sums[index]) if unit_stable and index in self.sums
                     and len(self.fmt[index]) == 1 and self.fmt[index].copy().pop()[0] == "number" else None}
                    for index in range(1, region.width+1)],
                "typed_rows": "exact_match", "lineage": "source_row_and_cell_coordinates",
                "multiplicity": "exact_per_source_row"}


def verify_extracted(connection, originals, selected):
    ledgers = {region.alias: Ledger(region) for region in selected}
    second = {region.alias: Ledger(region) for region in selected}
    observed = Counter()
    outcome = {}
    with ExitStack() as stack, localcontext() as ctx:
        stack.callback(originals.close)
        cursors = {region.alias: stack.enter_context(closing(source_rows(connection, region.alias)))
                   for region in selected}
        ctx.prec = 800
        for alias, row, present, expected in originals:
            actual = cursors[alias].fetchone()
            if actual != (row, present, expected):
                raise AuditError("export_row_mismatch")
            observed[alias] += 1
            ledgers[alias].observe(expected)
            second[alias].observe(actual[2])
        for region in selected:
            key = region.alias
            first, copied = ledgers[key].summary(region), second[key].summary(region)
            if (cursors[key].fetchone() is not None or observed[key] != region.rows or first != copied):
                raise AuditError("export_row_mismatch")
            outcome[key] = first
    if connection.execute("PRAGMA quick_check").fetchone() != ("ok",):
        raise AuditError("export_row_mismatch")
    return outcome


def source_rows(database, alias):
    return database.execute(f'SELECT * FROM "{table_name(alias)}" ORDER BY source_row')


def ordered(payload, indexes):
    lookup = {item[0]: item for item in json.loads(payload)}
    return compact([lookup[index] for index in indexes if index in lookup])


def create_model(database, target, operations, by_alias):
    documentation = []
    verified = []
    for operation in operations:
        aliases = operation["regions"]
        alias, kind = aliases[0], operation["op"]
        name = "M_" + table_name(alias)
        region = by_alias[alias]
        rows = region.rows
        if any(by_alias[key].formula_count for key in aliases):
            raise AuditError("invalid_plan_operation")
        if kind in ("rename", "reorder"):
            indexes = ([int(item[1:]) for item in operation["columns"]] if kind == "reorder"
                       else list(range(1, region.width+1)))
            if sorted(indexes) != list(range(1, region.width+1)):
                raise AuditError("invalid_plan_operation")
            ddl = f'CREATE TABLE "{name}" (source_row INTEGER PRIMARY KEY, row_present INTEGER, cells TEXT)'
            target.execute(ddl)
            target.executemany(f'INSERT INTO "{name}" VALUES (?,?,?)',
                               ((row, present, ordered(payload, indexes))
                                for row, present, payload in source_rows(database, alias)))
            with (closing(target.execute(f'SELECT * FROM "{name}" ORDER BY source_row')) as actual,
                  closing(source_rows(database, alias)) as original):
                for (i, p, expected), (j, q, candidate) in zip(original, actual, strict=True):
                    if (i, p, expected) != (j, q, ordered(candidate, range(1, region.width+1))):
                        raise AuditError("export_row_mismatch")
            documentation.append(ddl)
        elif kind == "append":
            if len(aliases) != 2 or not append_compatible(database, [by_alias[key] for key in aliases]):
                raise AuditError("invalid_plan_operation")
            ddl = (f'CREATE TABLE "{name}" (source_region TEXT, source_row INTEGER, row_present INTEGER, '
                   'cells TEXT, PRIMARY KEY(source_region,source_row))')
            target.execute(ddl)
            for key in aliases:
                target.executemany(f'INSERT INTO "{name}" VALUES (?,?,?,?)',
                                   ((key, *row) for row in source_rows(database, key)))
                with (closing(target.execute(f'SELECT source_row,row_present,cells FROM "{name}" '
                                             'WHERE source_region=? ORDER BY source_row', (key,))) as actual,
                      closing(source_rows(database, key)) as original):
                    if any(a != b for a, b in zip(original, actual, strict=True)):
                        raise AuditError("export_row_mismatch")
            rows = sum(by_alias[key].rows for key in aliases)
            documentation.append(ddl)
        elif kind == "decompose":
            match, dependent = (int(item[1:]) for item in operation["columns"])
            documentation.extend(decompose(database, target, alias, name, match, dependent))
        else:
            raise AuditError("invalid_plan_operation")
        verified.append({"model": name, "operation": kind, "source_regions": aliases,
                         "columns": operation["columns"], "rows": rows, "status": "verified"})
    target.commit()
    if target.execute("PRAGMA quick_check").fetchone() != ("ok",):
        raise AuditError("export_row_mismatch")
    return documentation, verified


def append_compatible(database, regions):
    left, right = regions
    if (left.role != right.role or left.role not in ("fact", "dimension", "reference", "mapping")
            or left.width != right.width or left.labels != right.labels):
        return False
    types = []
    for region in regions:
        found = set()
        for _, _, payload in source_rows(database, region.alias):
            for cell in json.loads(payload):
                if cell[1] != "blank":
                    found.add((cell[0], cell[1], cell[5], cell[6], cell[7]))
                if len(found) > region.width:
                    return False
        types.append(found)
    return types[0] == types[1] and len(types[0]) == left.width


def decompose(database, target, alias, name, determinant, dependent):
    base, dimension = name+"_base", name+"_dim"
    ddl = [
        f'CREATE TABLE "{base}" (source_row INTEGER PRIMARY KEY, row_present INTEGER, join_key TEXT, cells TEXT)',
        f'CREATE TABLE "{dimension}" (join_key TEXT PRIMARY KEY NOT NULL, dependent TEXT NOT NULL)',
    ]
    for statement in ddl:
        target.execute(statement)
    seen_values = {}
    with closing(source_rows(database, alias)) as original:
        for row, present, payload in original:
            values = {cell[0]: cell for cell in json.loads(payload)}
            key, dep = values.get(determinant), values.get(dependent)
            if key is None or dep is None or key[1] == "blank" or dep[1] == "blank":
                raise AuditError("lossless_join")
            key_val = (key[1], key[2])
            dep_val = (dep[1], dep[2])
            if key_val in seen_values and seen_values[key_val] != dep_val:
                raise AuditError("lossless_join")
            seen_values[key_val] = dep_val
            key_text, dep_text = compact(key), compact(dep)
            target.execute(f'INSERT OR IGNORE INTO "{dimension}" VALUES (?,?)', (key_text, dep_text))
            stored = target.execute(f'SELECT dependent FROM "{dimension}" WHERE join_key=?', (key_text,)).fetchone()
            if stored != (dep_text,):
                raise AuditError("lossless_join")
            del values[dependent]
            target.execute(f'INSERT INTO "{base}" VALUES (?,?,?,?)',
                           (row, present, key_text, compact(list(values.values()))))
    with (closing(target.execute(f'SELECT source_row,row_present,cells,dependent FROM "{base}" '
                                 f'JOIN "{dimension}" USING(join_key) ORDER BY source_row')) as join,
          closing(source_rows(database, alias)) as original):
        for (row, present, source), actual in zip(original, join, strict=True):
            restored = sorted([*json.loads(actual[2]), json.loads(actual[3])], key=lambda v: v[0])
            if (row, present, source) != (actual[0], actual[1], compact(restored)):
                raise AuditError("lossless_join")
    return ddl


def canonical_date_iso(cell_kind, raw_type, raw, date1904):
    if cell_kind != "date":
        return str(raw) if raw is not None else ""
    if raw_type == "d":
        return datetime.fromisoformat(raw).isoformat()
    kind, decoded = decode_date_serial(date1904, Decimal(raw))
    if kind != "date":
        raise AuditError("export_row_mismatch")
    return decoded.isoformat()


def infer_analytical_columns(database, region, used_cols):
    stats = [{
        "kinds": set(), "formats": set(), "has_formula": False,
        "max_scale": 0, "abs_ints": [], "invalid_dec": False,
    } for _ in range(region.width)]
    with closing(source_rows(database, region.alias)) as cursor:
        for _, _, payload in cursor:
            for cell in json.loads(payload):
                col_idx, kind, value, raw_type, raw, style, fmt, code, formula, cached, options = cell
                if not 1 <= col_idx <= region.width:
                    continue
                st = stats[col_idx - 1]
                if formula is not None:
                    st["has_formula"] = True
                if kind == "blank":
                    continue
                st["kinds"].add(kind)
                if kind in ("number", "currency", "percent"):
                    st["formats"].add((kind, fmt, code))
                    try:
                        d = Decimal(raw)
                        if not d.is_finite():
                            st["invalid_dec"] = True
                        else:
                            norm = d.normalize()
                            exp = norm.as_tuple().exponent
                            scale = max(0, -exp) if isinstance(exp, int) else 999
                            st["max_scale"] = max(st["max_scale"], scale)
                            st["abs_ints"].append((abs(d), scale))
                    except (InvalidOperation, TypeError, ValueError):
                        st["invalid_dec"] = True
    specs = []
    for idx in range(region.width):
        header = region.labels[idx] if idx < len(region.labels) else f"Column {idx+1}"
        col_name = safe_sql_name(header, used_cols, f"col_{idx+1:03}")
        st = stats[idx]
        kinds = st["kinds"]
        policy = "text"
        scale = 0
        scaled_name = None
        if kinds and kinds <= {"number", "currency", "percent"} and not st["has_formula"] and len(st["formats"]) == 1 and not st["invalid_dec"]:
            max_scale = st["max_scale"]
            if max_scale == 0:
                total_abs = sum(int(val) for val, _ in st["abs_ints"])
                if total_abs <= INT64_SUM_BOUND:
                    policy = "exact_integer"
                else:
                    policy = "exact_decimal_text"
            elif 1 <= max_scale <= 6:
                factor = Decimal(10) ** max_scale
                total_abs = sum(int((val * factor).to_integral_exact()) for val, _ in st["abs_ints"])
                if total_abs <= INT64_SUM_BOUND:
                    policy = "scaled_integer_with_text"
                    scale = max_scale
                    scaled_name = safe_sql_name(f"{col_name}_scaled_1e{scale}", used_cols, f"{col_name}_scaled")
                else:
                    policy = "exact_decimal_text"
            else:
                policy = "exact_decimal_text"
        elif kinds == {"date"} and not st["has_formula"]:
            policy = "iso_date_text"
        elif kinds == {"boolean"} and not st["has_formula"]:
            policy = "boolean_integer"
        specs.append({
            "index": idx + 1,
            "source_header": header,
            "sql_name": col_name,
            "scaled_sql_name": scaled_name,
            "type_policy": policy,
            "scale_exponent": scale if policy == "scaled_integer_with_text" else 0,
            "divisor": (10 ** scale) if policy == "scaled_integer_with_text" else None,
        })
    return specs


def analytical_cell_values(cell, spec, date1904):
    if cell is None or cell[1] == "blank":
        return (None, None) if spec["scaled_sql_name"] else (None,)
    _, kind, value, raw_type, raw, _, _, _, _, _, _ = cell
    pol = spec["type_policy"]
    if pol == "exact_integer":
        return (int(Decimal(raw)),)
    if pol == "scaled_integer_with_text":
        factor = Decimal(10) ** spec["scale_exponent"]
        scaled = int((Decimal(raw) * factor).to_integral_exact())
        return (raw, scaled)
    if pol == "exact_decimal_text":
        return (raw,)
    if pol == "iso_date_text":
        return (canonical_date_iso(kind, raw_type, raw, date1904),)
    if pol == "boolean_integer":
        return (1 if raw == "1" else 0,)
    if kind == "date":
        return (canonical_date_iso(kind, raw_type, raw, date1904),)
    if kind in ("number", "currency", "percent", "identifier_format", "date_serial", "date_fictitious"):
        return (raw if raw is not None else "",)
    if kind == "boolean":
        return ("1" if raw == "1" else "0",)
    return (value if value is not None else "",)


def build_analytical_projection(stage, database, selected, sheets, date1904, operations, by_alias,
                                model_db, limits, joins):
    analytics = stage / "analytics"
    analytics.mkdir()
    used_tables = {"_analytical_mapping"}
    ddl_statements = []
    mapping_tables = []
    example_queries = []
    verified_tables = {}
    with ExitStack() as stack:
        adb = stack.enter_context(closing(connect_output(analytics / "analytical.sqlite", limits)))
        map_ddl = (
            'CREATE TABLE "_analytical_mapping" ('
            '"table_name" TEXT NOT NULL, "source_region" TEXT NOT NULL, '
            '"column_index" INTEGER NOT NULL, "column_name" TEXT NOT NULL, '
            '"scaled_column_name" TEXT, "type_policy" TEXT NOT NULL, '
            '"scale_exponent" INTEGER NOT NULL, "divisor" INTEGER, '
            '"source_header" TEXT NOT NULL, '
            'PRIMARY KEY("table_name", "column_index"))'
        )
        adb.execute(map_ddl)
        ddl_statements.append(map_ddl)
        by_region_sql = {}
        for region in selected:
            base_slug = region.name or f"{sheets[region.sheet]}_{region.alias}"
            tbl_name = safe_sql_name(f"a_{base_slug}", used_tables, f"a_region_{table_name(region.alias)}")
            used_cols = {"_source_region", "_source_row", "_row_present"}
            col_specs = infer_analytical_columns(database, region, used_cols)
            col_defs = [
                '"_source_region" TEXT NOT NULL',
                '"_source_row" INTEGER NOT NULL PRIMARY KEY',
                '"_row_present" INTEGER NOT NULL CHECK("_row_present" IN (0, 1))',
            ]
            select_cols = ['"_source_region"', '"_source_row"', '"_row_present"']
            for spec in col_specs:
                qcol = quote_ident(spec["sql_name"])
                if spec["type_policy"] == "exact_integer":
                    col_defs.append(f"{qcol} INTEGER")
                elif spec["type_policy"] == "boolean_integer":
                    col_defs.append(f'{qcol} INTEGER CHECK({qcol} IN (0, 1))')
                else:
                    col_defs.append(f"{qcol} TEXT")
                select_cols.append(qcol)
                if spec["scaled_sql_name"]:
                    qsc = quote_ident(spec["scaled_sql_name"])
                    col_defs.append(f"{qsc} INTEGER")
                    select_cols.append(qsc)
            create_sql = f"CREATE TABLE {quote_ident(tbl_name)} ({', '.join(col_defs)})"
            adb.execute(create_sql)
            ddl_statements.append(create_sql)
            placeholders = ", ".join("?" for _ in select_cols)
            insert_sql = f"INSERT INTO {quote_ident(tbl_name)} VALUES ({placeholders})"
            batch = []
            with closing(source_rows(database, region.alias)) as cursor:
                for row, present, payload in cursor:
                    by_col = {cell[0]: cell for cell in json.loads(payload)}
                    out_row = [region.alias, row, present]
                    for spec in col_specs:
                        out_row.extend(analytical_cell_values(by_col.get(spec["index"]), spec, date1904))
                    batch.append(tuple(out_row))
                    if len(batch) >= 512:
                        adb.executemany(insert_sql, batch)
                        batch.clear()
                if batch:
                    adb.executemany(insert_sql, batch)
            adb.executemany(
                'INSERT INTO "_analytical_mapping" VALUES (?,?,?,?,?,?,?,?,?)',
                [(tbl_name, region.alias, s["index"], s["sql_name"], s["scaled_sql_name"],
                  s["type_policy"], s["scale_exponent"], s["divisor"], s["source_header"])
                 for s in col_specs],
            )
            # Independent row-by-row pre-publish verification against canonical source
            row_count = 0
            select_q = f'SELECT {", ".join(select_cols)} FROM {quote_ident(tbl_name)} ORDER BY "_source_row"'
            with (closing(source_rows(database, region.alias)) as orig_cur,
                  closing(adb.execute(select_q)) as ana_cur):
                for (row, present, payload), actual in zip(orig_cur, ana_cur, strict=True):
                    by_col = {cell[0]: cell for cell in json.loads(payload)}
                    expected = [region.alias, row, present]
                    for spec in col_specs:
                        expected.extend(analytical_cell_values(by_col.get(spec["index"]), spec, date1904))
                    if tuple(expected) != actual:
                        raise AuditError("export_row_mismatch")
                    # Cross-check scaled integer exactness back to Decimal
                    pos = 3
                    for spec in col_specs:
                        if spec["scaled_sql_name"]:
                            raw_txt, scaled_val = actual[pos], actual[pos + 1]
                            if raw_txt is not None:
                                if Decimal(scaled_val) / (Decimal(10) ** spec["scale_exponent"]) != Decimal(raw_txt):
                                    raise AuditError("export_row_mismatch")
                            pos += 2
                        else:
                            pos += 1
                    row_count += 1
            if row_count != region.rows:
                raise AuditError("export_row_mismatch")
            by_region_sql[region.alias] = (tbl_name, col_specs)
            verified_tables[region.alias] = {"table": tbl_name, "rows": row_count, "columns": len(col_specs)}
            mapping_tables.append({
                "table_name": tbl_name,
                "source_region": region.alias,
                "source_sheet": sheets[region.sheet],
                "source_table_name": region.name or None,
                "rows": row_count,
                "columns": col_specs,
            })

        # Add analytical model projections when approved operations were also executed
        model_analytical = []
        if operations and model_db is not None:
            for op in operations:
                kind = op["op"]
                aliases = op["regions"]
                lead = aliases[0]
                base_tbl, lead_specs = by_region_sql[lead]
                if kind in ("rename", "reorder"):
                    indexes = ([int(item[1:]) for item in op["columns"]] if kind == "reorder"
                               else list(range(1, by_alias[lead].width + 1)))
                    ordered_specs = [lead_specs[i - 1] for i in indexes]
                    proj_cols = ['"_source_region"', '"_source_row"', '"_row_present"']
                    for sp in ordered_specs:
                        proj_cols.append(quote_ident(sp["sql_name"]))
                        if sp["scaled_sql_name"]:
                            proj_cols.append(quote_ident(sp["scaled_sql_name"]))
                    m_name = safe_sql_name(f"m_{base_tbl}_{kind}", used_tables, f"m_{table_name(lead)}")
                    view_sql = f'CREATE VIEW {quote_ident(m_name)} AS SELECT {", ".join(proj_cols)} FROM {quote_ident(base_tbl)}'
                    adb.execute(view_sql)
                    ddl_statements.append(view_sql)
                    cnt = adb.execute(f"SELECT count(*) FROM {quote_ident(m_name)}").fetchone()[0]
                    if cnt != by_alias[lead].rows:
                        raise AuditError("export_row_mismatch")
                    model_analytical.append({"name": m_name, "operation": kind, "rows": cnt})
                elif kind == "append":
                    right_tbl, right_specs = by_region_sql[aliases[1]]
                    if [s["type_policy"] for s in lead_specs] != [s["type_policy"] for s in right_specs]:
                        # Compatible fallback: expose exact text/matching typed columns via UNION ALL view
                        common_cols = ['"_source_region"', '"_source_row"', '"_row_present"']
                        left_exprs = list(common_cols)
                        right_exprs = list(common_cols)
                        for sl, sr in zip(lead_specs, right_specs, strict=True):
                            ql, qr = quote_ident(sl["sql_name"]), quote_ident(sr["sql_name"])
                            left_exprs.append(f"CAST({ql} AS TEXT) AS {ql}" if sl["type_policy"] != sr["type_policy"] else ql)
                            right_exprs.append(f"CAST({qr} AS TEXT) AS {ql}" if sl["type_policy"] != sr["type_policy"] else f"{qr} AS {ql}")
                    else:
                        left_exprs = ['"_source_region"', '"_source_row"', '"_row_present"']
                        right_exprs = ['"_source_region"', '"_source_row"', '"_row_present"']
                        for sl, sr in zip(lead_specs, right_specs, strict=True):
                            ql, qr = quote_ident(sl["sql_name"]), quote_ident(sr["sql_name"])
                            left_exprs.append(ql)
                            right_exprs.append(f"{qr} AS {ql}")
                            if sl["scaled_sql_name"] and sr["scaled_sql_name"] and sl["scale_exponent"] == sr["scale_exponent"]:
                                qsl, qsr = quote_ident(sl["scaled_sql_name"]), quote_ident(sr["scaled_sql_name"])
                                left_exprs.append(qsl)
                                right_exprs.append(f"{qsr} AS {qsl}")
                    m_name = safe_sql_name(f"m_{base_tbl}_appended", used_tables, f"m_{table_name(lead)}_appended")
                    view_sql = (
                        f'CREATE VIEW {quote_ident(m_name)} AS '
                        f'SELECT {", ".join(left_exprs)} FROM {quote_ident(base_tbl)} '
                        f'UNION ALL '
                        f'SELECT {", ".join(right_exprs)} FROM {quote_ident(right_tbl)}'
                    )
                    adb.execute(view_sql)
                    ddl_statements.append(view_sql)
                    cnt = adb.execute(f"SELECT count(*) FROM {quote_ident(m_name)}").fetchone()[0]
                    if cnt != by_alias[lead].rows + by_alias[aliases[1]].rows:
                        raise AuditError("export_row_mismatch")
                    model_analytical.append({"name": m_name, "operation": kind, "rows": cnt})
                elif kind == "decompose":
                    det_idx, dep_idx = (int(item[1:]) for item in op["columns"])
                    det_spec = lead_specs[det_idx - 1]
                    dep_spec = lead_specs[dep_idx - 1]
                    base_cols = ['"_source_region"', '"_source_row"', '"_row_present"']
                    for sp in lead_specs:
                        if sp["index"] != dep_idx:
                            base_cols.append(quote_ident(sp["sql_name"]))
                            if sp["scaled_sql_name"]:
                                base_cols.append(quote_ident(sp["scaled_sql_name"]))
                    dim_cols = [quote_ident(det_spec["sql_name"])]
                    if det_spec["scaled_sql_name"]:
                        dim_cols.append(quote_ident(det_spec["scaled_sql_name"]))
                    dim_cols.append(quote_ident(dep_spec["sql_name"]))
                    if dep_spec["scaled_sql_name"]:
                        dim_cols.append(quote_ident(dep_spec["scaled_sql_name"]))
                    m_base = safe_sql_name(f"m_{base_tbl}_base", used_tables, f"m_{table_name(lead)}_base")
                    m_dim = safe_sql_name(f"m_{base_tbl}_dim", used_tables, f"m_{table_name(lead)}_dim")
                    v_base = f'CREATE VIEW {quote_ident(m_base)} AS SELECT {", ".join(base_cols)} FROM {quote_ident(base_tbl)}'
                    v_dim = f'CREATE VIEW {quote_ident(m_dim)} AS SELECT DISTINCT {", ".join(dim_cols)} FROM {quote_ident(base_tbl)}'
                    adb.execute(v_base)
                    adb.execute(v_dim)
                    ddl_statements.extend((v_base, v_dim))
                    qdet = quote_ident(det_spec["sql_name"])
                    rejoined = adb.execute(
                        f'SELECT count(*) FROM {quote_ident(m_base)} b '
                        f'JOIN {quote_ident(m_dim)} d ON b.{qdet} = d.{qdet}'
                    ).fetchone()[0]
                    if rejoined != by_alias[lead].rows:
                        raise AuditError("lossless_join")
                    model_analytical.append({"name": m_base, "dim": m_dim, "operation": kind, "rows": rejoined})

        adb.commit()
        if adb.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise AuditError("export_row_mismatch")

    # Build readable example queries (SELECT, GROUP BY, JOIN)
    for region in selected:
        tbl_name, col_specs = by_region_sql[region.alias]
        qtbl = quote_ident(tbl_name)
        preview_cols = ", ".join(quote_ident(s["sql_name"]) for s in col_specs[:5])
        example_queries.append(
            f"-- Preview rows for {region.alias}\n"
            f'SELECT "_source_row", "_row_present", {preview_cols} FROM {qtbl} WHERE "_row_present" = 1 LIMIT 20;'
        )
        dim_col = next((s for s in col_specs if s["type_policy"] == "text"), None)
        num_col = next((s for s in col_specs if s["type_policy"] in ("exact_integer", "scaled_integer_with_text")), None)
        if dim_col and num_col:
            qdim = quote_ident(dim_col["sql_name"])
            if num_col["scaled_sql_name"]:
                qnum = quote_ident(num_col["scaled_sql_name"])
                div = num_col["divisor"]
                example_queries.append(
                    f"-- Exact scaled integer aggregation (divide by {div} for decimal scale)\n"
                    f'SELECT {qdim}, COUNT(*) AS row_count, SUM({qnum}) AS exact_scaled_sum '
                    f'FROM {qtbl} WHERE "_row_present" = 1 GROUP BY {qdim};'
                )
            else:
                qnum = quote_ident(num_col["sql_name"])
                example_queries.append(
                    f"-- Exact integer aggregation\n"
                    f'SELECT {qdim}, COUNT(*) AS row_count, SUM({qnum}) AS exact_sum '
                    f'FROM {qtbl} WHERE "_row_present" = 1 GROUP BY {qdim};'
                )
    for src_col_alias, tgt_col_alias in joins:
        src_reg, src_c = src_col_alias.rsplit("/", 1)
        tgt_reg, tgt_c = tgt_col_alias.rsplit("/", 1)
        if src_reg in by_region_sql and tgt_reg in by_region_sql:
            stbl, sspecs = by_region_sql[src_reg]
            ttbl, tspecs = by_region_sql[tgt_reg]
            scol = sspecs[int(src_c[1:]) - 1]["sql_name"]
            tcol = tspecs[int(tgt_c[1:]) - 1]["sql_name"]
            example_queries.append(
                f"-- Candidate join {src_col_alias} -> {tgt_col_alias}\n"
                f"SELECT s.{quote_ident(scol)}, COUNT(*) AS matched_rows "
                f"FROM {quote_ident(stbl)} s JOIN {quote_ident(ttbl)} t "
                f"ON s.{quote_ident(scol)} = t.{quote_ident(tcol)} "
                f'WHERE s."_row_present" = 1 GROUP BY s.{quote_ident(scol)};'
            )

    (analytics / "schema.sql").write_text(";\n".join(ddl_statements) + ";\n", encoding="utf-8")
    json_file(analytics / "analytical_mapping.json", {
        "schema": SCHEMA,
        "authoritative_canonical_layer": "extracted/tables.sqlite",
        "date_system": 1904 if date1904 else 1900,
        "type_policy_notes": {
            "exact_integer": "Homogeneous non-formula integer column within signed 64-bit SUM safety bound.",
            "scaled_integer_with_text": "Exact decimal text preserved verbatim alongside scaled 64-bit INTEGER (_scaled_1eN); divide SUM by divisor.",
            "exact_decimal_text": "Exact decimal text preserved verbatim; NEVER coerced to SQLite REAL; aggregate in Python Decimal.",
            "iso_date_text": "ISO-8601 date/datetime text.",
            "boolean_integer": "0/1 integer boolean.",
            "text": "Preserves leading zeros, error tokens, and empty string '' distinct from SQL NULL (absent/blank).",
        },
        "tables": mapping_tables,
        "models": model_analytical,
    })
    (analytics / "example_queries.sql").write_text("\n\n".join(example_queries) + "\n", encoding="utf-8")
    return {"status": "verified", "tables": verified_tables, "models": model_analytical}


_EXPORT_BLOCKING_PARTIALS = {
    "cell_budget", "shared_strings_restricted", "hidden_cells_skipped",
    "workbook_restricted", "xml_dependency", "unknown_cell_types",
    "hidden_scope", "worksheet_unavailable", "table_unavailable",
    "region_budget", "architecture_region_budget",
}


def _incomplete_export_reasons(result, selected, chosen):
    reasons = set(result.export_blocks)
    reasons.update(result.partial & _EXPORT_BLOCKING_PARTIALS)
    found = {r.alias for r in selected}
    for alias in chosen or ():
        if alias not in found:
            reasons.add(f"unknown_region:{alias}")
    if not selected:
        reasons.add("no_resolved_regions")
    for region in selected:
        if not region.rows:
            reasons.add(f"{region.alias}:empty_region")
        for flag in region.flags:
            reasons.add(f"{region.alias}:{flag}")
        if not region.resolved and not region.flags:
            reasons.add(f"{region.alias}:unresolved_region")
    return tuple(sorted(reasons))


def extract(stage, stream, policy, limits, result, source_hash, chosen, plan, formula_data, analytical_sql=False):
    selected = [r for r in result.regions if (r.alias in chosen if chosen else r.resolved and r.rows)]
    if (not selected or chosen and {r.alias for r in selected} != set(chosen)
            or result.export_blocks or "cell_budget" in result.partial):
        raise AuditError("incomplete_export", details=_incomplete_export_reasons(result, selected, chosen))
    if any(not region.resolved or not region.rows or "uninterpreted_value" in region.flags for region in selected):
        raise AuditError("incomplete_export", details=_incomplete_export_reasons(result, selected, chosen))
    if any(region.formula_count for region in selected) and not formula_data:
        raise AuditError("formula_export_permission", 2)
    if sum(region.rows for region in selected) > limits.export_rows:
        raise AuditError("export_row_budget")
    by_alias = {region.alias: region for region in selected}
    operations = approved_operations(plan, result, source_hash, by_alias) if plan else ()
    docs = stage / "documentation"
    files = stage / "extracted"
    docs.mkdir()
    files.mkdir()
    local_result = AnalysisResult(policy.mode, limits)
    try:
        with ExitStack() as stack:
            stream.seek(0)
            package = stack.enter_context(Package(stream, limits))
            reader = WorkbookReader(package, policy, local_result, stack)
            reader.load()
            database = stack.enter_context(closing(connect_output(files / "tables.sqlite", limits)))
            with closing(region_records(reader, selected, formula_data)) as records:
                write_extracted(database, records, selected, limits)
            reader.scanned_rows = reader.scanned_cells = 0
            validation = verify_extracted(database, region_records(reader, selected, formula_data), selected)
            model_checks = []
            target = None
            if operations:
                physical = stage / "model"
                physical.mkdir()
                target = stack.enter_context(closing(connect_output(physical / "data_model.sqlite", limits)))
                ddl, model_checks = create_model(database, target, operations, by_alias)
                (physical / "schema.sql").write_text(";\n".join(ddl)+";\n", encoding="utf-8")
            sheets = {sheet.alias: sheet.name for sheet in reader.sheets if reader.accessible(sheet)}
            analytical_info = None
            if analytical_sql:
                analytical_info = build_analytical_projection(
                    stage, database, selected, sheets, reader.date1904, operations, by_alias,
                    target, limits, result.joins,
                )
            exported_body_cells = sum(outcome["explicit_cells"] for outcome in validation.values())
            cov = dict(result.coverage) if result.coverage else {}
            total_resolved_body = cov.get("resolved_region_body_cells", exported_body_cells)
            cov["exported_region_body_cells"] = exported_body_cells
            cov["unselected_region_body_cells"] = max(0, total_resolved_body - exported_body_cells)
            cov["absent_exported_positions"] = sum(
                outcome["rows"] * outcome["columns"] - outcome["explicit_cells"]
                for outcome in validation.values()
            )
            all_resolved = [r for r in result.regions if r.resolved and r.rows]
            cov["selected_region_extraction_coverage"] = (
                "all_resolved_regions" if len(selected) == len(all_resolved) else "selected_regions_subset"
            )
            cov["extraction_fidelity"] = "exact_canonical_roundtrip"
            json_file(docs / "source_mapping.json", {
                "schema": SCHEMA, "date_system": 1904 if reader.date1904 else 1900,
                "regions": [dict(r.geometry(), sheet_name=sheets[r.sheet], observed_headers=list(r.labels),
                                 heading_parts=r.heading_parts,
                                 source_table_name=r.name or None, physical_table=table_name(r.alias))
                            for r in selected], "model": model_checks,
                "cell_payload": ["relative_column", "kind", "value", "xml_type", "xml_v", "style_id", "format_id",
                                 "format_code", "formula", "cached", "formula_attributes"],
                "row_present": "0 marks absence of the physical worksheet row; omitted payload cells were absent",
            })
            json_file(docs / "validation.json", {"schema": SCHEMA, "source_sha256": source_hash,
                      "scope": "selected_regions_only", "status": "verified", "regions": validation,
                      "models": model_checks, "analytical_sql": analytical_info,
                      "coverage": cov,
                      "selected_region_pass_is_not_full_workbook_reconstruction": True,
                      "numeric_context_digits": 800,
                      "cache_freshness": "not_evaluated", "workbook_objects": "outside_canonical_scope"})
    except ValueError:
        raise AuditError("export_row_mismatch") from None
    except sqlite3.Error:
        raise AuditError("export_storage", 5) from None
    for alias, outcome in validation.items():
        result.add("Validation", alias, "canonical_roundtrip", outcome["rows"], "exact", outcome["rows"],
                   "typed_cells_row_presence_and_duplicate_multiplicity")
        if analytical_info and alias in analytical_info["tables"]:
            result.add("Validation", alias, "analytical_roundtrip", analytical_info["tables"][alias]["rows"],
                       "exact", analytical_info["tables"][alias]["rows"], "analytical_sql_projection_verified")
    for check in model_checks:
        result.add("Validation", check["model"], "model_reconciliation", check["rows"], "exact", check["rows"],
                   check["operation"])
    if analytical_info:
        for m_info in analytical_info["models"]:
            result.add("Validation", m_info["name"], "analytical_model_roundtrip", m_info["rows"], "exact",
                       m_info["rows"], m_info["operation"])


def seal(stage, source_hash, byte_limit):
    files = {}
    used = 0
    for path in sorted(stage.rglob("*")):
        if not path.is_file():
            continue
        used += path.stat().st_size
        if used > byte_limit:
            raise AuditError("export_storage", 5)
        checksum = sha256()
        with path.open("rb") as stream:
            while block := stream.read(1024*1024):
                checksum.update(block)
        files[path.relative_to(stage).as_posix()] = checksum.hexdigest()
    json_file(stage / "manifest.json", {"schema": SCHEMA, "source_sha256": source_hash, "files": files})
