"""Bounded sparse profiling with Decimal Welford and deterministic reservoir sampling."""
from collections import Counter
from decimal import Context, Decimal, localcontext
from hashlib import blake2b
from random import Random
import re
from statistics import median

from .extractor import MAX_ROW, Table

IDENTIFIER = re.compile(r"(?:^|[\W_])(?:id|identifier|kimlik|tc|iban|code|kod|sku|numara|sicil|telefon|phone|account|hesap)(?:$|[\W_])", re.I)
UNKNOWN = {"unsupported", "unknown", "unavailable"}
MEASURES = {"number", "percent"}
FINGERPRINT_CONTEXT = Context(prec=128)
WELFORD_CONTEXT = Context(prec=64)


def display_decimal(value):
    if value is None:
        return None
    with localcontext() as ctx:
        ctx.prec = 12
        rounded = +value
    if rounded.is_zero():
        return 0
    return float(rounded) if -250 <= rounded.adjusted() <= 250 else str(rounded)


def quantile(values, percentile):
    if not values:
        return None
    h = Decimal(len(values) - 1) * Decimal(percentile)
    lower = int(h)
    return values[lower] + (h - lower) * (values[min(lower + 1, len(values)-1)] - values[lower])


def fingerprint(kind, value):
    if isinstance(value, Decimal):
        value = value.normalize(context=FINGERPRINT_CONTEXT) if value else Decimal(0)
    return blake2b(f"{kind}\x00{value}".encode("utf-8"), digest_size=16).digest()


class DistinctBudget:
    def __init__(self, max_items):
        self.remaining = max_items

    def add(self, seen, token, per_group):
        if token in seen:
            return False
        if len(seen) >= per_group or not self.remaining:
            self.remaining += len(seen)
            seen.clear()
            return None
        seen.add(token)
        self.remaining -= 1
        return True


class Column:
    def __init__(self, label, limits, budget):
        self.limits = limits
        self.budget = budget
        self.identifier = bool(IDENTIFIER.search(label))
        self.kinds = Counter()
        self.distinct = None if self.identifier else set()
        self.n = 0
        self.mean = self.m2 = Decimal(0)
        self.sample = []
        self.rng = Random(0)

    def observe(self, cell, need_token=True):
        kind, value = cell.kind, cell.value
        if kind == "blank" or (kind == "text" and value.strip() == ""):
            return None
        self.kinds[kind] += 1
        if kind in UNKNOWN:
            return None
        digest = (
            fingerprint(kind, value)
            if (need_token or self.distinct is not None or self.identifier or kind == "identifier_format")
            else None
        )
        if self.identifier or kind == "identifier_format":
            return digest
        if self.distinct is not None and self.budget.add(self.distinct, digest, self.limits.distinct) is None:
            self.distinct = None
        if kind in MEASURES:
            ctx = WELFORD_CONTEXT
            self.n += 1
            delta = ctx.subtract(value, self.mean)
            self.mean = ctx.add(self.mean, ctx.divide(delta, Decimal(self.n)))
            self.m2 = ctx.add(self.m2, ctx.multiply(delta, ctx.subtract(value, self.mean)))
            if len(self.sample) < self.limits.sample:
                self.sample.append(value)
            elif (slot := self.rng.randrange(self.n)) < self.limits.sample:
                self.sample[slot] = value
        return digest

    def report(self, result, scope, rows, incomplete):
        add = lambda label, value=None, state="exact", n=None, note="": result.add(
            "Data Profile", scope, label, value, state, n, note
        )
        floor = self.limits.min_group
        observed = sum(self.kinds.values())
        missing = rows - observed
        unknown = sum(self.kinds[kind] for kind in UNKNOWN)
        if rows < floor or self.identifier or self.kinds.get("identifier_format"):
            add("column_statistics", state="not_available", note="privacy_suppressed")
            return
        scan = "partial" if incomplete else "exact"
        if unknown or 0 < min(missing, observed) < floor:
            add("missing_rate", state="not_available", note="privacy_or_unknown")
        else:
            add("missing_rate", round(missing / rows, 12), scan, rows)
        if any(count < floor for count in self.kinds.values()):
            add("type_distribution", state="not_available", note="privacy_suppressed")
        else:
            for kind, count in sorted(self.kinds.items()):
                if observed == rows or missing == 0 or missing >= floor:
                    add(kind, count, scan, rows)
        if self.distinct is None:
            add("uniqueness", state="partial", note="distinct_budget")
            result.partial.add("distinct_budget")
        elif unknown or observed < floor or 0 < missing < floor:
            add("uniqueness", state="not_available", note="privacy_or_unknown")
        elif 0 < min(len(self.distinct), observed-len(self.distinct)) < floor:
            add("uniqueness", state="not_available", note="privacy_suppressed")
        else:
            add("uniqueness", round(len(self.distinct) / observed, 12), scan, observed)
        if self.n < floor or self.n != observed or len(self.kinds) != 1 or 0 < missing < floor:
            add("numeric_summary", state="not_available", note="homogeneous_numeric_required")
            return
        frequencies = Counter(self.sample)
        dominant = max(frequencies.values(), default=0)
        if (self.m2 == 0 or len(frequencies) <= 2 or
                dominant and len(self.sample)-dominant < floor and dominant >= len(self.sample)*.8):
            add("mean", state="not_available", note="privacy_suppressed")
            if self.m2 == 0:
                add("sample_variance", 0, scan, self.n, "constant_location_suppressed")
                add("mad_flags", state="not_available", note="mad_zero")
            return
        add("mean", display_decimal(self.mean), scan, self.n)
        add("sample_variance", display_decimal(self.m2 / (self.n-1)), scan, self.n)
        values = sorted(self.sample)
        method = "reservoir" if len(values) < self.n else "type7"
        state = "partial" if incomplete else "sampled" if method == "reservoir" else "exact"
        q1, q3 = quantile(values, ".25"), quantile(values, ".75")
        iqr = q3 - q1
        center = median(values)
        mad = median(abs(value - center) for value in values)
        add("iqr", display_decimal(iqr), state, len(values), method)
        add("mad", display_decimal(mad), state, len(values), method)
        lower, upper = q1 - Decimal("1.5") * iqr, q3 + Decimal("1.5") * iqr
        flags = sum(value < lower or value > upper for value in values)
        self.anomaly(add, "iqr_flags", flags, len(values), state, method)
        if mad:
            flags = sum(Decimal("0.67449") * abs(value-center) > Decimal("3.5") * mad for value in values)
            self.anomaly(add, "mad_flags", flags, len(values), state, method)
        else:
            add("mad_flags", state="not_available", note="mad_zero")

    def anomaly(self, add, label, count, n, state, note):
        if 0 < min(count, n-count) < self.limits.min_group:
            add(label, state="not_available", note="privacy_suppressed")
        else:
            add(label, count, state, n, note)


class Region:
    def __init__(self, table, limits, budget, ordinal, candidate=False, column_count=None):
        self.table = table
        self.limits = limits
        self.budget = budget
        self.ordinal = ordinal
        self.candidate = candidate
        self.first = table.first_row + table.headers
        self.last = table.last_row - table.totals
        self.width = table.last_col - table.first_col + 1
        self.stop = False
        self.last_seen = table.first_row
        self.columns = [Column(table.labels[i] if i < len(table.labels) else "", limits, budget)
                        for i in range(min(self.width, limits.columns) if column_count is None else column_count)]
        self.signatures = set() if len(self.columns) == self.width else None
        self.duplicates = 0
        self.checked = 0

    def observe(self, row):
        if self.stop or not self.first <= row.number <= self.last:
            return
        need_tok = self.signatures is not None
        cells = row.cells
        first_col = self.table.first_col
        last_col = self.table.last_col
        cols = self.columns
        n_cols = len(cols)
        if not need_tok and not self.candidate and cells and cells[0].col >= first_col and cells[-1].col <= last_col:
            self.last_seen = row.number
            for cell in cells:
                idx = cell.col - first_col
                if idx < n_cols:
                    cols[idx].observe(cell, need_token=False)
            return
        subset = {cell.col - first_col: cell for cell in cells
                  if first_col <= cell.col <= last_col}
        if self.candidate and (row.number != self.last_seen + 1 or
                               sum(cell.kind not in ("blank", "unavailable") and
                                   not (cell.kind == "text" and not cell.value.strip())
                                   for cell in subset.values()) * 2 < self.width):
            self.stop = True
            return
        self.last_seen = row.number
        tokens = {}
        need_tok = self.signatures is not None
        for index, cell in subset.items():
            if index < len(self.columns):
                tokens[index] = self.columns[index].observe(cell, need_token=need_tok)
        if self.signatures is not None and len(tokens) == self.width and all(tokens.values()):
            self.checked += 1
            signature = blake2b(b"".join(tokens[i] for i in sorted(tokens)), digest_size=16).digest()
            added = self.budget.add(self.signatures, signature, self.limits.distinct)
            if added is None:
                self.signatures = None
            elif not added:
                self.duplicates += 1

    def report(self, result, sheet, incomplete):
        scope = f"{sheet}/T{self.ordinal:03}"
        if self.candidate:
            rows = max(0, self.last_seen - self.first + 1)
        elif incomplete:
            rows = max(0, min(self.last, self.last_seen) - self.first + 1)
        else:
            rows = max(0, self.last - self.first + 1)
        state = "partial" if incomplete else "exact"
        add = lambda label, value=None, status=state, n=None, note="": result.add(
            "Data Profile", scope, label, value, status, n, note
        )
        add("region_rows", rows, note="density_candidate" if self.candidate else "excel_table")
        add("region_columns", self.width)
        if len(self.columns) < self.width:
            add("profiled_columns", len(self.columns), "partial", note="column_budget")
            result.partial.add("column_budget")
        if self.signatures is None:
            add("duplicate_candidates", status="partial", note="duplicate_budget")
            if len(self.columns) == self.width:
                result.partial.add("duplicate_budget")
        elif (self.checked < self.limits.min_group or
              0 < rows-self.checked < self.limits.min_group or
              0 < min(self.duplicates, self.checked-self.duplicates) < self.limits.min_group):
            add("duplicate_candidates", status="not_available", note="privacy_or_unknown")
        else:
            add("duplicate_candidates", self.duplicates, state, self.checked, "complete_eligible_rows")
        for i, col in enumerate(self.columns, 1):
            col.report(result, f"{scope}/C{i:03}", rows, incomplete)


def candidate_table(row):
    cells = [cell for cell in row.cells if cell.kind != "blank"]
    if len(cells) < 2 or cells[-1].col-cells[0].col+1 != len(cells):
        return None
    text = tuple(cell.value[:256] if cell.kind == "text" and cell.value.strip() else "" for cell in cells)
    if sum(bool(label) for label in text) * 4 < len(cells) * 3:
        return None
    return Table(row.number, cells[0].col, MAX_ROW, cells[-1].col, 1, 0, None, text)
