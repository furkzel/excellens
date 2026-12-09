"""Bounded workbook region discovery and local semantic evidence."""
from collections import Counter
from dataclasses import dataclass, field
from random import Random
import re
import unicodedata

from .models import AnalysisResult
from .extractor import Table
from .profiling import DistinctBudget, Region
from .security import AuditError

DEFAULT_LEXICON = {
    "identifier": "id identifier kimlik code kod key anahtar sku numara identifiant",
    "temporal": "date tarih dönem donem period month ay year yıl yil trimestre exercice",
    "dimension": "category kategori type tip region bölge bolge segment product ürün urun country pays produit",
    "numeric_measure": "quantity amount tutar adet measure miktar volume count montant quantite",
    "percentage_rate": "ratio rate yüzde yuzde oran percent taux pct",
    "currency_amount": "currency para tutar premium prim amount montant eur usd try gbp",
    "text": "note description açıklama aciklama name ad nom libelle",
    "boolean": "boolean flag active aktif true false",
}
CONCEPTS = {
    "GWP": ("gwp", "gross written premium", "brut uretim", "brut yazilan prim", "primes brutes emises"),
    "Actual": ("actual", "actuals", "gerceklesen", "reel", "fiili"),
    "Budget": ("budget", "butce", "planlanan", "budgete"),
    "Variance": ("variance", "sapma", "fark", "ecart"),
    "Growth": ("growth", "buyume", "artis", "croissance"),
    "Achievement": ("achievement", "gerceklesme orani", "atteinte"),
    "Ratio": ("ratio", "oran", "marj", "margin", "taux"),
}
DOMAIN_CONCEPTS = {
    "Net_Earned_Premium": ("net earned premium", "net kazanilmis prim", "nep"),
    "Net_Written_Premium": ("net written premium", "net yazilan prim", "nwp"),
    "Gross_Earned_Premium": ("gross earned premium", "brut kazanilmis prim", "gep"),
    "Paid_Claims": ("paid claims", "odenen hasar", "odenen tazminat"),
    "Incurred_Claims": ("incurred claims", "gerceklesmis hasar", "muallak hasar"),
}
CURRENCIES = {"usd", "eur", "try", "gbp", "cad", "chf"}
NEGATIVE = (
    {"gross": "gross", "brut": "gross", "net": "net"},
    {"written": "written", "yazilan": "written", "earned": "earned", "kazanilmis": "earned"},
    {"paid": "paid", "odenen": "paid", "incurred": "incurred", "gerceklesmis": "incurred"},
    {"actual": "actual", "gerceklesen": "actual", "fiili": "actual", "reel": "actual",
     "budget": "budget", "butce": "budget", "planlanan": "budget", "budgete": "budget",
     "variance": "variance", "sapma": "variance", "fark": "variance", "ecart": "variance"},
    {key: key for key in CURRENCIES},
    {"month": "month", "monthly": "month", "ay": "month", "aylik": "month",
     "annual": "year", "year": "year", "yearly": "year", "yillik": "year",
     "daily": "day", "gunluk": "day", "quarterly": "quarter", "quarter": "quarter"},
)
FOOTERS = {"total", "subtotal", "grand total", "toplam", "ara toplam", "genel toplam", "sous total"}
NUMERICAL = {"number", "percent", "currency"}
FORMULA_OR_UNKNOWN = {"unsupported", "unavailable", "unknown"}


def tokens(text):
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", text)
    folded = unicodedata.normalize("NFKD", text.casefold().replace("ı", "i"))
    plain = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return frozenset(re.findall(r"[^\W_]+", plain))


def jaccard(a, b):
    union = a | b
    return len(a & b) / len(union) if union else None


def confidence(parts):
    weights = {"header": 0.35, "type": 0.5, "uniqueness": 0.15}
    denominator = sum(weights[name] for name, value in parts.items() if value is not None)
    return (sum(weights[name]*value for name, value in parts.items() if value is not None) /
            denominator if denominator else None)


def conflict(left, right):
    for variants in NEGATIVE:
        a = {variants[key] for key in left if key in variants}
        b = {variants[key] for key in right if key in variants}
        if (a and b and a != b) or len(a) > 1 or len(b) > 1:
            return True
    return False


def concept(label):
    vocabulary = tokens(label)
    if "net" in vocabulary or "earned" in vocabulary or "kazanilmis" in vocabulary:
        if vocabulary & {"gwp", "prim", "premium", "uretim"}:
            return None
    for key, variants in CONCEPTS.items():
        if any(tokens(variant) <= vocabulary for variant in variants):
            return key
    return None


def domain_concept(label):
    vocabulary = tokens(label)
    for key, variants in DOMAIN_CONCEPTS.items():
        if any(tokens(variant) <= vocabulary for variant in variants):
            return key
    return concept(label)


def currency_suffix(label):
    vocabulary = tokens(label)
    found = sorted(c.upper() for c in vocabulary & CURRENCIES)
    return found[0] if len(found) == 1 else ("MIXED" if found else None)


def observe_type(cell):
    if cell is None or cell.kind == "blank":
        return None
    if cell.kind in FORMULA_OR_UNKNOWN or cell.formula is not None:
        return None
    if cell.kind == "text" and (not cell.value.strip() or len(cell.value) > 1024):
        return None
    kind = cell.kind
    if kind in ("currency", "percent"):
        return (kind, cell.format_id, cell.format_code, cell.value)
    if kind in ("date", "date_serial", "date_fictitious", "error"):
        return (kind, cell.source_value if cell.source_value is not None else cell.value)
    return (kind, cell.value)


@dataclass(slots=True)
class ColumnFacts:
    alias: str
    vocabulary: frozenset
    role: str
    kinds: Counter
    score: float | None
    evidence: str


def column_facts(index, region, limits, lexicon):
    label = region.labels[index] if index < len(region.labels) else ""
    words = tokens(label)
    observed = [record[index] for record in region.sample if record[index] is not None]
    kinds = Counter(value[0] for value in observed)
    primary = kinds.most_common(1)[0][0] if kinds else None
    unique = len(set(observed))/len(observed) if len(observed) >= limits.min_group else None
    stable = primary is not None and kinds[primary] >= limits.min_group and len(kinds) == 1
    candidates = []
    for role, vocabulary in lexicon.items():
        header = int(bool(words & vocabulary)) if words and vocabulary else None
        fits = {
            "identifier": primary in ("text", "number", "identifier_format"),
            "temporal": primary in ("date", "date_serial", "date_fictitious"),
            "dimension": primary in ("text", "number"),
            "numeric_measure": primary == "number",
            "percentage_rate": primary == "percent",
            "currency_amount": primary == "currency",
            "text": primary == "text",
            "boolean": primary == "boolean",
        }[role]
        if role in ("identifier", "dimension") and not header:
            continue
        if role == "dimension" and words & lexicon["identifier"]:
            continue
        if role == "currency_amount" and primary != "currency":
            fits = False
        evidence = {"header": header, "type": int(fits) if stable else None,
                    "uniqueness": unique if role == "identifier" and region.coverage == "exact" else None}
        if evidence["type"] != 1:
            continue
        score = confidence(evidence)
        shown = "; ".join(f"{key}={value:.3f}" if value is not None else f"{key}=N/A"
                          for key, value in evidence.items())
        candidates.append((score, role, shown))
    candidates.sort(reverse=True)
    alias = f"{region.alias}/C{index+1:03}"
    if not candidates or candidates[0][0] < .58 or (
        len(candidates) > 1 and candidates[0][0]-candidates[1][0] < .12
    ):
        return ColumnFacts(alias, words, "unknown", kinds, None, "insufficient_or_conflicting_evidence")
    score, role, explanation = candidates[0]
    return ColumnFacts(alias, words, role, kinds, score, explanation)


@dataclass(slots=True)
class RegionSpec:
    alias: str
    sheet: str
    kind: str
    header: int
    first: int
    last: int
    left: int
    right: int
    labels: tuple[str, ...]
    name: str = ""
    reason: str = "excel_table"
    flags: set[str] = field(default_factory=set)
    sample: list[tuple] = field(default_factory=list)
    observed: int = 0
    sample_bytes: int = 0
    random: Random = field(default_factory=lambda: Random(0))
    columns: list[ColumnFacts] = field(default_factory=list)
    coverage: str = "exact"
    role: str = "unclassified"
    formula_count: int = 0
    resolved: bool = True
    profile: Region | None = None
    heading_parts: tuple = ()
    totals: int = 0
    header_cells: int = 0
    body_cells: int = 0
    footer_cells: int = 0
    footer_coords: list = field(default_factory=list)
    excluded_rows: frozenset[int] = field(default_factory=frozenset)
    expected_types: tuple[str, ...] = ()

    @property
    def width(self):
        return self.right-self.left+1

    @property
    def rows(self):
        total = max(0, self.last - self.first + 1)
        if not self.excluded_rows:
            return total
        return max(0, total - sum(1 for r in self.excluded_rows if self.first <= r <= self.last))

    def geometry(self):
        return {"id": self.alias, "sheet": self.sheet, "kind": self.kind,
                "header": self.header, "first": self.first, "last": self.last,
                "left": self.left, "right": self.right, "grain": self.role,
                "excluded_rows": sorted(self.excluded_rows),
                "columns": [f"C{i:03}" for i in range(1, self.width+1)]}


def overlaps(a, b):
    return max(a[0], b[0]) <= min(a[2], b[2]) and max(a[1], b[1]) <= min(a[3], b[3])


def region_bounds(region):
    return (region.header, region.left, max(region.header, region.last), region.right)


def header_groups(cells):
    """A header segment has adjacent, distinct, non-formula text cells."""
    group = []
    for cell in cells:
        text = cell.value if cell.kind == "text" and cell.formula is None else ""
        if not text or not text.strip() or len(text) > 255 or (group and cell.col != group[-1].col+1):
            if len(group) >= 2:
                yield group
            group = []
        if text and text.strip() and len(text) <= 255:
            group.append(cell)
    if len(group) >= 2:
        yield group


_SUBHEADER_HINTS = frozenset({
    "eur", "usd", "try", "gbp", "cad", "chf", "pct", "rate", "unit", "birim",
    "qty", "amount", "tutar", "date", "tarih", "id", "code", "name", "type",
    "status", "q1", "q2", "q3", "q4", "actual", "budget", "plan", "total",
    "jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec",
})
_ID_VALUE_RE = re.compile(r"^[A-Za-z]{0,4}[-_]?\d{2,}$")


class Discovery:
    def __init__(self, reader, sheet, tables, study, manual_overrides=()):
        self.reader, self.sheet, self.study = reader, sheet, study
        self.explicit = []
        self.active = []
        self.complete = []
        self.kv_active = {}
        self.previous = 0
        self.previous_text = {}
        self.prev_other_cols = set()
        self.standalone_formula_cells = 0
        self.other_non_tabular_cells = 0
        self.standalone_formula_coords = []
        self.merge_heads = {}
        for merge in sheet.merges:
            self.merge_heads.setdefault(merge[0], []).append(merge)
        for ov in manual_overrides or ():
            if not self.reserve():
                break
            labels = ov.column_names or tuple(f"Column {i}" for i in range(1, ov.width + 1))
            region = RegionSpec(
                "", sheet.alias, "manual", ov.first_row,
                ov.data_first, ov.data_last, ov.first_col, ov.last_col,
                labels, ov.name or "", reason="manual_region_override",
                role=ov.intended_grain,
                excluded_rows=frozenset(ov.excluded_rows),
                expected_types=ov.expected_types,
            )
            self.explicit.append(region)
        for table in tables:
            if not self.reserve():
                break
            region = RegionSpec("", sheet.alias, "explicit", table.first_row,
                                table.first_row+table.headers, table.last_row-table.totals,
                                table.first_col, table.last_col, table.labels, table.name,
                                totals=table.totals)
            if len(table.labels) != region.width:
                region.flags.add("column_definition_incomplete")
            if not table.headers:
                region.reason = "excel_table_without_header_row"
            self.explicit.append(region)

    def reserve(self):
        if self.study.regions_used >= self.reader.package.limits.regions:
            self.reader.result.partial.add("architecture_region_budget")
            self.reader.result.export_blocks.add("architecture_region_budget")
            return False
        self.study.regions_used += 1
        return True

    def retain(self, region, cells):
        region.observed += 1
        region.formula_count += sum(cell.formula is not None for cell in cells)
        if any(cell.kind in FORMULA_OR_UNKNOWN for cell in cells):
            region.flags.add("uninterpreted_value")
        if region.width > self.reader.package.limits.columns:
            region.flags.add("relationship_column_budget")
            return
        limits = self.reader.package.limits
        slot = region.observed-1
        if slot >= limits.relation_rows:
            slot = region.random.randrange(region.observed)
        if slot >= limits.relation_rows or slot > len(region.sample):
            return
        index = {cell.col: cell for cell in cells}
        values = tuple(observe_type(index.get(col)) for col in range(region.left, region.right+1))
        cost = 48 + 112*len(values) + sum(4*len(v[-1]) for v in values if v and isinstance(v[-1], str))
        old = 0
        if slot < len(region.sample):
            previous = region.sample[slot]
            old = 48 + 112*len(previous) + sum(4*len(v[-1]) for v in previous if v and isinstance(v[-1], str))
        if self.study.sample_bytes + cost-old > limits.relation_bytes:
            region.flags.add("relationship_memory_budget")
            return
        self.study.sample_bytes += cost-old
        region.sample_bytes += cost-old
        if slot == len(region.sample):
            region.sample.append(values)
        else:
            region.sample[slot] = values

    def profile_row(self, region, row, cells):
        if region.profile is None:
            limits = self.reader.package.limits
            amount = min(region.width, self.study.profile_columns, limits.columns)
            if not amount:
                return
            table = Table(region.header, region.left, 1_048_576, region.right,
                          region.first-region.header, 0, None, region.labels)
            region.profile = Region(table, limits, self.study.distinct, 1, column_count=amount)
            self.study.profile_columns -= amount
        if cells is row.cells:
            region.profile.observe(row)
        else:
            from .models import Row
            region.profile.observe(Row(row.sheet, row.number, tuple(cells)))

    def explicit_row(self, row, assigned):
        for region in self.explicit:
            if region.header <= row.number <= region.last + region.totals and row.restricted:
                region.flags.add("hidden_intersection")
            if not row.restricted and region.header <= row.number <= region.last + region.totals:
                cells = [c for c in row.cells if region.left <= c.col <= region.right]
                unseen = [c for c in cells if c.col not in assigned]
                assigned.update(c.col for c in unseen)
                if region.kind == "manual" and region.excluded_rows and row.number in region.excluded_rows:
                    region.footer_cells += len(unseen)
                    if unseen and len(region.footer_coords) < 32:
                        span = (f"{self.sheet.alias}/R{row.number}C{unseen[0].col}:C{unseen[-1].col}"
                                if len(unseen) > 1 else f"{self.sheet.alias}/R{row.number}C{unseen[0].col}")
                        region.footer_coords.append(span)
                    continue
                if row.number < region.first:
                    region.header_cells += len(unseen)
                    if region.kind == "manual" and row.number == region.header and all(
                        lbl.startswith("Column ") for lbl in region.labels
                    ):
                        by_col = {c.col: c for c in cells}
                        observed_labels = []
                        for col_i in range(region.left, region.right + 1):
                            cell = by_col.get(col_i)
                            if cell is not None and cell.kind == "text" and str(cell.value).strip():
                                observed_labels.append(str(cell.value).strip()[:255])
                            else:
                                observed_labels.append(f"Column {col_i - region.left + 1}")
                        region.labels = tuple(observed_labels)
                elif row.number <= region.last:
                    region.body_cells += len(unseen)
                    self.retain(region, cells)
                    self.profile_row(region, row, cells)
                else:
                    region.footer_cells += len(unseen)
                    if unseen and len(region.footer_coords) < 32:
                        span = (f"{self.sheet.alias}/R{row.number}C{unseen[0].col}:C{unseen[-1].col}"
                                if len(unseen) > 1 else f"{self.sheet.alias}/R{row.number}C{unseen[0].col}")
                        region.footer_coords.append(span)

    def observe(self, row):
        if (not row.restricted and len(self.explicit) == 1 and not self.active
                and not self.merge_heads.get(row.number)):
            r = self.explicit[0]
            if r.first <= row.number <= r.last and (
                not row.cells or (r.left <= row.cells[0].col and row.cells[-1].col <= r.right)
            ):
                r.body_cells += len(row.cells)
                self.retain(r, row.cells)
                self.profile_row(r, row, row.cells)
                self.previous = row.number
                self.previous_text.clear()
                self.prev_other_cols.clear()
                return
        assigned = set()
        self.explicit_row(row, assigned)
        if row.restricted or (self.previous and row.number != self.previous + 1):
            self.complete.extend(self.active)
            self.active.clear()
            self.previous_text.clear()
            self.prev_other_cols.clear()
            for kv in list(self.kv_active.values()):
                if kv.rows >= 2 and self.reserve():
                    self.complete.append(kv)
                else:
                    self.other_non_tabular_cells += kv.body_cells
            self.kv_active.clear()
        self.previous = row.number
        if row.restricted:
            return
        opened = []
        remaining = []
        for region in self.active:
            segment = [c for c in row.cells if region.left <= c.col <= region.right and c.kind != "blank"]
            raw_seg = [c for c in row.cells if region.left <= c.col <= region.right and c.col not in assigned]
            texts = tuple(c.value.strip() if c.kind == "text" else "" for c in segment)
            footer = bool(texts and " ".join(sorted(tokens(texts[0]))) in FOOTERS)
            footer = footer or bool(texts and texts[0].casefold().strip() in FOOTERS)
            repeat = tuple(s.casefold() for s in texts) == tuple(s.casefold() for s in region.labels)
            sparse_keep = (
                not footer
                and not repeat
                and region.width >= 4
                and region.observed >= 2
                and (len(segment) >= 2 or (len(segment) == 1 and segment[0].col == region.left))
            )
            unmerged_subhdr = (
                not footer
                and not repeat
                and row.number == region.first
                and len(segment) == region.width
                and all(c.kind == "text" and c.formula is None and 1 <= len(str(c.value).strip()) <= 40 for c in segment)
                and not any(_ID_VALUE_RE.match(str(c.value).strip()) for c in segment)
                and any(bool(tokens(t) & _SUBHEADER_HINTS) or "%" in t for t in texts)
            )
            if footer or repeat or (len(segment)*2 < region.width and not sparse_keep):
                if footer or repeat:
                    region.reason = "footer_excluded" if footer else "repeated_header_split"
                    if footer:
                        opened.append((region.left, region.right))
                        region.footer_cells += len(raw_seg)
                        assigned.update(c.col for c in raw_seg)
                        if raw_seg and len(region.footer_coords) < 32:
                            span = (f"{self.sheet.alias}/R{row.number}C{raw_seg[0].col}:C{raw_seg[-1].col}"
                                    if len(raw_seg) > 1 else f"{self.sheet.alias}/R{row.number}C{raw_seg[0].col}")
                            region.footer_coords.append(span)
                self.complete.append(region)
            elif (
                (row.number == region.first and texts and all(texts)
                 and any(overlaps(m, region_bounds(region)) for m in self.merge_heads.get(region.header, ())))
                or unmerged_subhdr
            ):
                if len(texts) == region.width:
                    region.heading_parts = ((region.header, region.labels), (row.number, texts))
                    region.labels = tuple((a + " " + b).strip()[:255]
                                          for a, b in zip(region.labels, texts, strict=True))
                region.header_cells += len(raw_seg)
                assigned.update(c.col for c in raw_seg)
                region.first += 1
                region.reason = "stacked_merged_header" if not unmerged_subhdr else "multi_row_header"
                remaining.append(region)
            else:
                region.last = row.number
                region.body_cells += len(raw_seg)
                assigned.update(c.col for c in raw_seg)
                self.retain(region, segment)
                self.profile_row(region, row, segment)
                remaining.append(region)
        self.active = remaining
        claimed = [(r.left, r.right) for r in self.active] + opened + [
            (r.left, r.right) for r in self.explicit if r.header <= row.number <= r.last + r.totals]
        claimed_columns = {i for lo, hi in claimed for i in range(lo, hi+1)}
        for group in header_groups(c for c in row.cells if c.col not in claimed_columns):
            labels = tuple(c.value for c in group)
            if len(set(label.strip().casefold() for label in labels)) < 2 or labels[0].strip().casefold() in FOOTERS:
                continue
            if not self.reserve():
                break
            left, right = group[0].col, group[-1].col
            headings = [m for m in self.merge_heads.get(row.number-1, ()) if m[2] == row.number-1 and
                        m[1] <= left and m[3] >= right and m[1] in self.previous_text]
            has_heading = len(headings) == 1
            spec = RegionSpec("", self.sheet.alias, "inferred", row.number-int(has_heading),
                              row.number+1, row.number, left, right, labels,
                              reason="stacked_merged_header" if has_heading else "dense_contiguous_header_and_body",
                              heading_parts=((row.number-1, (self.previous_text[headings[0][1]],)),
                                             (row.number, labels)) if has_heading else ())
            hdr_cells = [c for c in row.cells if left <= c.col <= right and c.col not in assigned]
            spec.header_cells += len(hdr_cells)
            assigned.update(c.col for c in hdr_cells)
            if has_heading:
                moved = [col for col in self.prev_other_cols if left <= col <= right]
                self.other_non_tabular_cells -= len(moved)
                spec.header_cells += len(moved)
                self.prev_other_cols.difference_update(moved)
            self.active.append(spec)
        unassigned = [c for c in row.cells if c.col not in assigned]
        # Track compact 2-column headerless parameter key-value blocks on unassigned cells
        if len(unassigned) == 2 and unassigned[1].col == unassigned[0].col + 1:
            kc, vc = unassigned[0], unassigned[1]
            kv_pair = (kc.col, vc.col)
            if (
                kc.kind == "text"
                and kc.formula is None
                and kc.value
                and 1 <= len(kc.value.strip()) <= 80
                and vc.formula is None
                and vc.kind not in ("blank", "unknown", "unsupported", "unavailable")
                and not (vc.kind == "text" and not str(vc.value).strip())
            ):
                kv_reg = self.kv_active.get(kv_pair)
                if kv_reg is None:
                    kv_reg = RegionSpec(
                        "", self.sheet.alias, "inferred", row.number, row.number, row.number,
                        kc.col, vc.col, ("Parameter", "Value"), reason="parameter_key_value_block",
                    )
                    self.kv_active[kv_pair] = kv_reg
                kv_reg.last = row.number
                kv_reg.body_cells += 2
                self.retain(kv_reg, (kc, vc))
                self.profile_row(kv_reg, row, (kc, vc))
                assigned.update(kv_pair)
                unassigned = []
        else:
            for kv_key in list(self.kv_active):
                kv_reg = self.kv_active.pop(kv_key)
                if kv_reg.rows >= 2 and self.reserve():
                    self.complete.append(kv_reg)
                else:
                    self.other_non_tabular_cells += kv_reg.body_cells
        for cell in unassigned:
            if cell.formula is not None:
                self.standalone_formula_cells += 1
                if len(self.standalone_formula_coords) < 32:
                    self.standalone_formula_coords.append(f"{self.sheet.alias}/R{row.number}C{cell.col}")
            else:
                self.other_non_tabular_cells += 1
        heads = {m[1] for m in self.merge_heads.get(row.number, ())}
        self.previous_text = ({cell.col:cell.value for cell in row.cells if cell.col in heads
                               and cell.kind=="text" and cell.formula is None and len(cell.value)<=255}
                              if heads else {})
        self.prev_other_cols = {c.col for c in unassigned if c.formula is None} if heads else set()

    def finish(self):
        for kv in list(self.kv_active.values()):
            if kv.rows >= 2 and self.reserve():
                self.complete.append(kv)
            else:
                self.other_non_tabular_cells += kv.body_cells
        self.kv_active.clear()
        regions = self.explicit + sorted(self.complete + self.active, key=lambda r: (r.header, r.left, r.right))
        for i, region in enumerate(regions, 1):
            region.alias = f"{self.sheet.alias}/T{i:03}"
            bounds = region_bounds(region)
            if any(
                overlaps(bounds, region_bounds(other))
                and not (region.kind == "manual" and other.kind == "inferred")
                for other in regions
                if other is not region
            ):
                region.flags.add("overlapping_regions")
            if any(region.left <= hi and region.right >= lo for lo, hi in self.sheet.hidden_columns):
                region.flags.add("hidden_intersection")
            if region.kind == "manual" and ("hidden_intersection" in region.flags or self.sheet.hidden_rows):
                raise AuditError("restricted_override", 4, (f"{self.sheet.alias}:hidden_intersection",))
            if self.sheet.merge_limit or any(overlaps(m, (region.first, region.left, region.last, region.right))
                                             for m in self.sheet.merges if region.rows):
                region.flags.add("merged_body")
            if region.kind == "inferred" and not region.observed:
                region.kind = "unresolved"
                region.reason = "header_without_observed_body"
            invalid = {"overlapping_regions", "hidden_intersection", "merged_body", "column_definition_incomplete"}
            region.resolved = not bool(region.flags & invalid) and region.kind != "unresolved"
            region.coverage = ("partial" if self.reader.read_limit or not region.resolved
                               or region.observed != region.rows or
                               region.flags & {"relationship_memory_budget", "relationship_column_budget",
                                               "uninterpreted_value"}
                               else "sampled" if len(region.sample) < region.observed else "exact")
            if not region.resolved:
                region.sample.clear()
                self.study.coverage["unresolved_region_cells"] += (
                    region.header_cells + region.body_cells + region.footer_cells
                )
            else:
                self.study.coverage["resolved_region_header_cells"] += region.header_cells
                self.study.coverage["resolved_region_body_cells"] += region.body_cells
                self.study.coverage["excluded_subtotal_footer_cells"] += region.footer_cells
                self.study.coverage["absent_body_positions"] += max(0, region.rows * region.width - region.body_cells)
                if len(self.study.footer_coords) < 64:
                    self.study.footer_coords.extend(region.footer_coords[:64 - len(self.study.footer_coords)])
            self.study.accept(region, self.sheet)
        self.study.coverage["standalone_formula_cells"] += self.standalone_formula_cells
        self.study.coverage["other_non_tabular_cells"] += self.other_non_tabular_cells
        if len(self.study.standalone_formula_coords) < 64:
            self.study.standalone_formula_coords.extend(
                self.standalone_formula_coords[:64 - len(self.study.standalone_formula_coords)]
            )


class Study:
    def __init__(self, reader):
        self.reader = reader
        self.result: AnalysisResult = reader.result
        self.regions_used = self.sample_bytes = 0
        self.profile_columns = reader.package.limits.columns * 2
        self.distinct = DistinctBudget(reader.package.limits.distinct * 8)
        self.lexicon = {name: tokens(value) for name, value in DEFAULT_LEXICON.items()}
        for name, values in (reader.policy.lexicon or {}).items():
            self.lexicon[name] |= frozenset().union(*(tokens(value) for value in values))
        self.coverage = Counter({
            "resolved_region_header_cells": 0,
            "resolved_region_body_cells": 0,
            "excluded_subtotal_footer_cells": 0,
            "unresolved_region_cells": 0,
            "standalone_formula_cells": 0,
            "other_non_tabular_cells": 0,
            "absent_body_positions": 0,
        })
        self.footer_coords = []
        self.standalone_formula_coords = []

    def accept(self, region, sheet):
        result = self.result
        limits = self.reader.package.limits
        if region.kind == "manual":
            region.flags.add("manual_override")
        result.regions.append(region)
        lifecycle = "declared" if region.kind == "explicit" else "inferred" if region.resolved else "unresolved"
        result.add("Regions", region.alias, region.kind,
                   f"R{region.header}–{region.last} / C{region.left}–{region.right}",
                   lifecycle, region.rows, region.reason)
        if not region.resolved or region.coverage == "partial":
            result.partial.add("architecture_scope_partial")
        if not region.resolved:
            for reason in sorted(region.flags):
                result.add("Regions", region.alias, reason, state="unresolved")
            return
        result.describe(sheet.alias, sheet.name)
        result.describe(region.alias, region.name)
        from .v2.regions import detect_wide_monthly_matrix
        is_wide_m, _, _ = detect_wide_monthly_matrix(region.labels)
        if is_wide_m:
            region.flags.add("wide_monthly_matrix")
        region.columns = [column_facts(index, region, limits, self.lexicon)
                          for index in range(min(region.width, limits.columns))]
        roles = Counter(column.role for column in region.columns)
        matches = [domain_concept(label) for label in region.labels]
        currencies = [currency_suffix(label) for label in region.labels]
        if region.formula_count and any(matches):
            region.role = "KPI_report"
        elif region.formula_count:
            region.role = "calculation"
        elif roles["identifier"] >= 2 and not (roles["numeric_measure"] or roles["currency_amount"]):
            region.role = "mapping"
        elif roles["identifier"] and (roles["numeric_measure"] or roles["currency_amount"]):
            region.role = "fact"
        elif roles["identifier"] and roles["dimension"]:
            region.role = "dimension"
        elif roles["identifier"]:
            region.role = "reference"
        elif any(c == "Budget" for c in matches):
            region.role = "assumption"
        result.add("AS-IS", region.alias, "table_role", region.role, "candidate", region.rows,
                   "classification_and_row_grain_require_owner_confirmation")
        result.add("AS-IS", region.alias, "observation_coverage", len(region.sample), region.coverage,
                   region.rows, "deterministic_reservoir")
        if region.profile is not None:
            region.profile.ordinal = int(region.alias.rsplit("/T", 1)[1])
            region.profile.last = region.last
            region.profile.report(result, region.sheet, self.reader.read_limit)
            region.profile = None
        elif region.rows:
            result.add("Data Profile", region.alias, "column_statistics", state="not_available",
                       note="profile_column_budget_or_no_physical_records")
        for index, col in enumerate(region.columns):
            label = region.labels[index] if index < len(region.labels) else ""
            result.describe(col.alias, label)
            result.add("Semantics", col.alias, "column_role", col.role,
                       "candidate" if col.role != "unknown" else "not_available", len(region.sample), col.evidence)
            if col.score is not None:
                result.add("Semantics", col.alias, "evidence_score", round(col.score, 6),
                           "candidate", len(region.sample), "heuristic_not_probability")
            key = matches[index] if index < len(matches) else None
            curr = currencies[index] if index < len(currencies) else None
            if curr:
                result.add("Semantics", col.alias, "currency_context", curr, "candidate", 1,
                           "no_cross_currency_equivalence")
            if key and not (label and len(tokens(label)) > 20):
                note = "business_definition_missing; region_and_column_scope; requires_human_confirmation"
                if curr:
                    note += f"; currency={curr}"
                result.add("KPI Candidates", col.alias, key, state="candidate", n=1, note=note)
