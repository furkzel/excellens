"""Bounded, domain-independent relational discovery: keys, inclusion deps, cardinality, and functional deps."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import threading
from typing import Any

from src.security import AuditError

from .interpretation import project_region
from .join_counts import compare_counts
from .models import CellInfo, RegionInfo, SheetSummary, WorkbookOverview
from .session import RegionDataset, WorkbookSession
from .statistics import _MISSING_STATES, _lexical_mask, profile_dataset

MAX_TABLES_BUDGET = 20
MAX_COMPOSITE_CANDIDATES = 8
MAX_FD_DETERMINANTS = 12
MAX_FD_DEPENDENTS = 20


@dataclass(frozen=True, slots=True)
class CandidateKeyInfo:
    """Single or bounded composite candidate key with null/duplicate evidence."""

    table_id: str
    sheet_name: str
    region_name: str
    columns: tuple[str, ...]
    is_composite: bool
    row_count: int
    non_null_rows: int
    distinct_count: int
    uniqueness_ratio: float
    duplicate_groups: int
    null_conflicts: int
    format_consistency: float | None
    verification_status: str  # "exact_candidate" | "sampled_candidate" | "approximate"
    coverage_status: str


@dataclass(frozen=True, slots=True)
class InclusionDependencyInfo:
    """Value-set inclusion relationship and join multiplicity estimate between compatible columns."""

    rel_id: str
    left_table: str
    left_col: str
    right_table: str
    right_col: str
    left_distinct: int
    right_distinct: int
    matched_distinct: int
    inclusion_ratio: float
    matched_rows: int
    unmatched_rows: int
    type_compatible: bool
    cardinality: str  # "one_to_one" | "one_to_many" | "many_to_one" | "many_to_many" | "unmatched"
    left_duplicate_keys: int
    right_duplicate_keys: int
    estimated_join_rows: int
    multiplication_factor: float
    large_join_warning: bool
    coverage_status: str
    confirmation_status: str  # "unverified" | "confirmed" | "dismissed"
    evidence: str
    right_unmatched_rows: int = 0
    unmatched_distinct: int = 0
    right_unmatched_distinct: int = 0


@dataclass(frozen=True, slots=True)
class FunctionalDependencyInfo:
    """Bounded functional dependency (determinant -> dependent) with violation evidence."""

    table_id: str
    determinant_cols: tuple[str, ...]
    dependent_col: str
    group_count: int
    violation_groups: int
    violation_rows: int
    sample_violations: tuple[str, ...]
    status: str  # "exact" | "approximate" | "unverified"
    coverage_status: str


@dataclass(frozen=True, slots=True)
class RelationalTableNode:
    """Candidate analytical table node in the relational ERD."""

    table_id: str
    sheet_name: str
    region_id: str
    region_name: str
    cell_range: str
    row_count: int
    coverage_status: str
    columns: tuple[tuple[str, str, str], ...]  # (col_name, data_type, semantic_role)
    candidate_keys: tuple[CandidateKeyInfo, ...]


@dataclass(frozen=True, slots=True)
class RelationalDiscoveryReport:
    """Complete bounded relational discovery bundle for Data Studio Relations."""

    tables: tuple[RelationalTableNode, ...]
    keys: tuple[CandidateKeyInfo, ...]
    inclusions: tuple[InclusionDependencyInfo, ...]
    functional_deps: tuple[FunctionalDependencyInfo, ...]
    coverage_note: str
    budget_note: str


def _norm_key_token(cell: CellInfo) -> str | None:
    if cell.value_state in _MISSING_STATES:
        return None
    if cell.kind in ("number", "percent", "currency"):
        try:
            value = Decimal(cell.raw_value if cell.raw_value is not None else str(cell.value))
        except InvalidOperation:
            return None
        if not value.is_finite():
            return None
        if not value:
            return "n:0"
        # Canonical decimal without context rounding or expanding large exponents.
        sign, digits, exponent = value.as_tuple()
        coefficient = "".join(map(str, digits)).rstrip("0")
        return f"n:{sign}{coefficient}e{int(exponent) + len(digits) - len(coefficient)}"
    if cell.kind in ("date", "datetime", "time"):
        return f"d:{cell.value}"
    if cell.kind == "boolean":
        return f"b:{cell.value}"
    text = str(cell.value if cell.value is not None else cell.display).strip()
    return f"s:{text}" if text else None


def _types_compatible(type_a: str, type_b: str) -> bool:
    if type_a == type_b and type_a not in ("empty", "error"):
        return True
    if {type_a, type_b} <= {"number", "text"}:
        # Allow string-ID vs numeric-ID only if token overlap proves it; reject boolean/date cross-joins
        return True
    return False


def _discover_table_keys(
    table_id: str,
    ds: RegionDataset,
    col_types: dict[int, str],
    columns, counts_by_col,
) -> list[CandidateKeyInfo]:
    n_rows = len(ds.rows)
    if n_rows < 2:
        return []
    is_exact = (not ds.scope_truncated) and ds.coverage_status == "exact"
    keys_out: list[CandidateKeyInfo] = []
    comp_candidates: list[int] = []

    for ci, hdr in enumerate(ds.headers):
        tokens = columns[ci]
        non_null = [t for t in tokens if t is not None]
        nn_cnt = len(non_null)
        null_conf = n_rows - nn_cnt
        if nn_cnt == 0:
            continue
        counts = counts_by_col[ci]
        dist_cnt = len(counts)
        dup_groups = sum(1 for c in counts.values() if c > 1)
        uniq_ratio = dist_cnt / nn_cnt
        masks = Counter(_lexical_mask(ds.rows[i][ci].display) for i in range(min(500, n_rows)) if tokens[i] is not None)
        fmt_cons = (masks.most_common(1)[0][1] / max(1, sum(masks.values()))) if masks else None

        if uniq_ratio >= 0.98 and null_conf == 0:
            status = "exact_candidate" if (is_exact and uniq_ratio == 1.0) else "sampled_candidate" if not is_exact else "approximate"
            keys_out.append(
                CandidateKeyInfo(
                    table_id=table_id,
                    sheet_name=ds.sheet_name,
                    region_name=ds.region_name,
                    columns=(hdr,),
                    is_composite=False,
                    row_count=n_rows,
                    non_null_rows=nn_cnt,
                    distinct_count=dist_cnt,
                    uniqueness_ratio=round(uniq_ratio, 4),
                    duplicate_groups=dup_groups,
                    null_conflicts=null_conf,
                    format_consistency=round(fmt_cons, 4) if fmt_cons is not None else None,
                    verification_status=status,
                    coverage_status=ds.coverage_status,
                )
            )
        elif (
            0.15 <= uniq_ratio < 0.98
            and null_conf == 0
            and col_types.get(ci) in ("text", "number", "date")
            and len(comp_candidates) < MAX_COMPOSITE_CANDIDATES
        ):
            comp_candidates.append(ci)

    # Pruned 2-column composite key search only if no exact single-column key was found or <= 2 found
    if len(comp_candidates) >= 2 and len([k for k in keys_out if k.uniqueness_ratio == 1.0]) == 0:
        for i in range(len(comp_candidates)):
            for j in range(i + 1, len(comp_candidates)):
                ca, cb = comp_candidates[i], comp_candidates[j]
                pairs = []
                nulls = 0
                for ta, tb in zip(columns[ca], columns[cb]):
                    if ta is None or tb is None:
                        nulls += 1
                    else:
                        pairs.append((ta, tb))
                if nulls > 0 or not pairs:
                    continue
                cnts = Counter(pairs)
                dist_c = len(cnts)
                uniq_r = dist_c / len(pairs)
                if uniq_r >= 0.99:
                    dup_g = sum(1 for c in cnts.values() if c > 1)
                    status = "exact_candidate" if (is_exact and uniq_r == 1.0) else "sampled_candidate" if not is_exact else "approximate"
                    keys_out.append(
                        CandidateKeyInfo(
                            table_id=table_id,
                            sheet_name=ds.sheet_name,
                            region_name=ds.region_name,
                            columns=(ds.headers[ca], ds.headers[cb]),
                            is_composite=True,
                            row_count=n_rows,
                            non_null_rows=len(pairs),
                            distinct_count=dist_c,
                            uniqueness_ratio=round(uniq_r, 4),
                            duplicate_groups=dup_g,
                            null_conflicts=nulls,
                            format_consistency=None,
                            verification_status=status,
                            coverage_status=ds.coverage_status,
                        )
                    )
                    if len(keys_out) >= 6:
                        return keys_out
    return keys_out[:6]


def analyze_join_pair(
    left_ds: RegionDataset,
    left_col_idx: int,
    right_ds: RegionDataset,
    right_col_idx: int,
) -> dict[str, Any]:
    """Compute value-set overlap, join cardinality, unmatched counts, and estimated join size."""
    l_cnts: Counter[str] = Counter()
    r_cnts: Counter[str] = Counter()
    for r in left_ds.rows:
        t = _norm_key_token(r[left_col_idx])
        if t is not None:
            l_cnts[t] += 1
    for r in right_ds.rows:
        t = _norm_key_token(r[right_col_idx])
        if t is not None:
            r_cnts[t] += 1

    return compare_counts(l_cnts, r_cnts, len(left_ds.rows), len(right_ds.rows))[0]


def _discover_functional_deps(
    table_id: str,
    ds: RegionDataset,
    col_types: dict[int, str],
    col_tokens, counts_by_col, check,
) -> list[FunctionalDependencyInfo]:
    n_rows = len(ds.rows)
    if n_rows < 5 or len(ds.headers) < 2:
        return []
    is_exact = (not ds.scope_truncated) and ds.coverage_status == "exact"

    # Prune determinants: skip constants (dist <= 1) and unique keys (dist == n_rows, trivially determine everything)
    col_dist = [len(c) for c in counts_by_col]

    det_cols = [
        ci for ci in range(len(ds.headers))
        if 2 <= col_dist[ci] < n_rows and col_types.get(ci) in ("text", "number", "date")
    ][:MAX_FD_DETERMINANTS]
    dep_cols = [ci for ci in range(len(ds.headers)) if col_dist[ci] >= 2][:MAX_FD_DEPENDENTS]

    fds_out: list[FunctionalDependencyInfo] = []
    for di in det_cols:
        for pi in dep_cols:
            check()
            if di == pi:
                continue
            groups: dict[str, set[str]] = defaultdict(set)
            group_counts: Counter[str] = Counter()
            for r_i in range(n_rows):
                dt = col_tokens[di][r_i]
                pt = col_tokens[pi][r_i]
                if dt is None or pt is None:
                    continue
                groups[dt].add(pt)
                group_counts[dt] += 1
            if len(groups) < 2:
                continue
            bad_groups = [k for k, vals in groups.items() if len(vals) > 1]
            bad_rows = sum(group_counts[k] for k in bad_groups)
            viol_rate = len(bad_groups) / max(1, len(groups))
            if viol_rate > 0.05:
                continue
            samples = tuple(
                f"{k[2:]} -> {sorted(v[2:] for v in groups[k])[:3]}"
                for k in bad_groups[:4]
            )
            if not bad_groups:
                status = "exact" if is_exact else "unverified"
            else:
                status = "approximate"
            fds_out.append(
                FunctionalDependencyInfo(
                    table_id=table_id,
                    determinant_cols=(ds.headers[di],),
                    dependent_col=ds.headers[pi],
                    group_count=len(groups),
                    violation_groups=len(bad_groups),
                    violation_rows=bad_rows,
                    sample_violations=samples,
                    status=status,
                    coverage_status=ds.coverage_status,
                )
            )
            if len(fds_out) >= 24:
                return fds_out
    return fds_out


def relation_targets(overview, target_regions, active):
    targets = []
    if target_regions is not None:
        targets = [(sh, rg) for sh, rg in target_regions if sh.accessible]
    else:
        for sh in overview.sheets:
            if not sh.accessible:
                continue
            table_regs = [
                r for r in sh.regions
                if r.region_kind in ("conventional_table", "merged_header", "multi_level_header", "repeated_block", "manual")
            ]
            if table_regs:
                for r in table_regs:
                    targets.append((sh, r))
            elif not sh.discovered or (sh.populated_cells >= 4 and sh.observed_rows >= 2 and sh.observed_cols >= 2):
                targets.append((sh, None))
    if active and active[0].accessible and target_regions != []:
        targets = [(active[0], active[1])] + [t for t in targets if t[0].name != active[0].name]
    return targets


def dataset_identity(session, sheet, region):
    """Only data and interpretation inputs consumed by this projection."""
    scope = (sheet.name, region.region_id if region else "__sheet__")
    roles = tuple(sorted((key[2], value) for key, value in session.semantic_role_overrides.items()
                         if key[:2] == scope))
    return (scope, sheet.accessible, sheet.coverage, sheet.observed_rows, sheet.observed_cols,
            repr(region), repr(session.interpretation_overrides.get(scope)), roles)


def relation_identity(session, overview, targets, committed, exact):
    active = None
    if committed:
        plan, _ = committed
        source = session.get_sheet(plan.sheet_name)
        if source:
            active = (source, plan.region)
    selected = relation_targets(overview, targets, active)
    return (session.source_digest, session.snapshot_revision, targets is None, exact, repr(committed),
            len(selected), tuple(dataset_identity(session, sh, reg)
                                 for sh, reg in selected[:MAX_TABLES_BUDGET]))


def discover_relations(
    session: WorkbookSession,
    overview: WorkbookOverview,
    *,
    target_regions: list[tuple[SheetSummary, RegionInfo | None]] | None = None,
    row_budget: int = 25_000,
    max_tables: int = MAX_TABLES_BUDGET,
    active=None,
    exact=False,
    progress=None,
    cancel_event: threading.Event | None = None,
) -> RelationalDiscoveryReport:
    """Discover bounded keys, value-set inclusion dependencies, join multiplicity, and FDs on demand."""
    def check():
        if cancel_event and cancel_event.is_set():
            raise AuditError("cancelled", 130)

    targets = relation_targets(overview, target_regions, active)
    omitted = max(0, len(targets) - max_tables)
    targets = targets[:max_tables]

    datasets: list[tuple[str, RegionDataset, dict[int, str], dict[int, str]]] = []
    nodes: list[RelationalTableNode] = []
    all_keys: list[CandidateKeyInfo] = []
    all_fds: list[FunctionalDependencyInfo] = []
    pending = sum(sh.restriction_reason == "validation_pending" for sh in overview.sheets)
    excluded = sum(not sh.accessible for sh in overview.sheets) - pending
    any_partial = bool(omitted or pending or not targets)
    maps = []
    token_count = pair_count = 0
    retained = 0
    remaining = session.resources.available_bytes()
    if exact:
        row_budget = 1_048_576
    if progress:
        progress("Materializing", len(targets))

    for idx, (sh, reg) in enumerate(targets, start=1):
        if cancel_event and cancel_event.is_set():
            raise AuditError("cancelled", 130)
        ds = active[2] if active and active[2] is not None and sh is active[0] else project_region(
            session,
            sh,
            region=reg,
            projection_mode="typed_table",
            row_budget=row_budget,
            cancel_event=cancel_event,
        )
        if len(ds.rows) < 2 or len(ds.headers) < 1:
            any_partial = True
            continue
        if ds.scope_truncated or ds.coverage_status != "exact":
            any_partial = True

        if progress:
            progress("Profiling", idx)
        retained += len(ds.rows) * len(ds.headers) * 192
        if retained > remaining:
            raise session.resources.refusal("relations", retained)
        prof = profile_dataset(ds, role_overrides=session.semantic_role_overrides, cancel_event=cancel_event)
        col_types = {i: cp.dominant_type for i, cp in enumerate(prof.columns)}
        col_roles = {i: cp.semantic_role for i, cp in enumerate(prof.columns)}
        tbl_id = f"{sh.name}::{reg.name if reg else 'Sheet'}"
        columns, counts = [], []
        for ci in range(len(ds.headers)):
            check()
            tokens = [_norm_key_token(row[ci]) for row in ds.rows]
            token_count += len(tokens)
            columns.append(tokens)
            counts.append(Counter(t for t in tokens if t is not None))
        tbl_keys = _discover_table_keys(tbl_id, ds, col_types, columns, counts)
        tbl_fds = _discover_functional_deps(tbl_id, ds, col_types, columns, counts, check)
        del columns
        maps.append(counts)

        nodes.append(
            RelationalTableNode(
                table_id=tbl_id,
                sheet_name=sh.name,
                region_id=ds.region_id,
                region_name=ds.region_name,
                cell_range=ds.cell_range,
                row_count=len(ds.rows),
                coverage_status=ds.coverage_status,
                columns=tuple((cp.header, cp.dominant_type, cp.semantic_role) for cp in prof.columns),
                candidate_keys=tuple(tbl_keys),
            )
        )
        all_keys.extend(tbl_keys)
        all_fds.extend(tbl_fds)
        datasets.append((tbl_id, ds, col_types, col_roles))

    # Cross-table inclusion dependencies based purely on value-set overlap + type compatibility
    inclusions: list[InclusionDependencyInfo] = []
    rel_seq = 0
    reverse = {}
    if progress:
        progress("Searching", len(datasets))
    for i in range(len(datasets)):
        if cancel_event and cancel_event.is_set():
            raise AuditError("cancelled", 130)
        if len(inclusions) >= 40:
            break
        tid_a, ds_a, types_a, _ = datasets[i]
        for j in range(len(datasets)):
            if i == j:
                continue
            tid_b, ds_b, types_b, _ = datasets[j]
            # Limit right-hand columns to unique/high-cardinality key candidates or <=10 cols
            right_cols = [
                cb for cb in range(len(ds_b.headers))
                if types_b.get(cb) in ("text", "number", "date")
            ][:12]
            left_cols = [
                ca for ca in range(len(ds_a.headers))
                if types_a.get(ca) in ("text", "number", "date")
            ][:12]

            if exact:
                left_cols = range(len(ds_a.headers))
                right_cols = range(len(ds_b.headers))
            elif len(left_cols) < len(ds_a.headers) or len(right_cols) < len(ds_b.headers):
                any_partial = True
            for ca in left_cols:
                for cb in right_cols:
                    if cancel_event and cancel_event.is_set():
                        raise AuditError("cancelled", 130)
                    ta = types_a.get(ca, "empty")
                    tb = types_b.get(cb, "empty")
                    if not exact and not _types_compatible(ta, tb):
                        any_partial = True
                        continue
                    stats = reverse.pop((i, ca, j, cb), None)
                    if stats is None:
                        if len(reverse) >= 30000:
                            raise AuditError("memory_limit")
                        stats, reverse[j, cb, i, ca] = compare_counts(
                            maps[i][ca], maps[j][cb], len(ds_a.rows), len(ds_b.rows), check)
                        pair_count += 1
                    # Require meaningful value-set inclusion (>= 50% distinct overlap and >= 2 matched values)
                    if stats["matched_distinct"] == 0:
                        continue
                    if not exact and (stats["matched_distinct"] < 2 or stats["inclusion_ratio"] < 0.50):
                        continue
                    # Avoid trivial low-cardinality boolean/status coincidences (e.g., 2 values like Yes/No)
                    if not exact and stats["left_distinct"] <= 2 and stats["right_distinct"] <= 2:
                        continue
                    # Prefer target columns that are unique or near-unique keys when ratio < 0.85
                    r_uniq = stats["right_distinct"] / max(1, len(ds_b.rows))
                    if not exact and stats["inclusion_ratio"] < 0.85 and r_uniq < 0.80:
                        continue

                    rel_seq += 1
                    if rel_seq == 1 and progress:
                        progress("First overlap (matched distinct)", stats["matched_distinct"])
                    cov = (
                        "partial"
                        if (ds_a.coverage_status != "exact" or ds_b.coverage_status != "exact")
                        else "exact"
                    )
                    inclusions.append(
                        InclusionDependencyInfo(
                            rel_id=f"R{rel_seq}",
                            left_table=tid_a,
                            left_col=ds_a.headers[ca],
                            right_table=tid_b,
                            right_col=ds_b.headers[cb],
                            left_distinct=stats["left_distinct"],
                            right_distinct=stats["right_distinct"],
                            matched_distinct=stats["matched_distinct"],
                            inclusion_ratio=stats["inclusion_ratio"],
                            matched_rows=stats["matched_rows"],
                            unmatched_rows=stats["unmatched_rows"],
                            right_unmatched_rows=stats["right_unmatched_rows"],
                            unmatched_distinct=stats["unmatched_distinct"],
                            right_unmatched_distinct=stats["right_unmatched_distinct"],
                            type_compatible=(ta == tb),
                            cardinality=stats["cardinality"],
                            left_duplicate_keys=stats["left_duplicate_keys"],
                            right_duplicate_keys=stats["right_duplicate_keys"],
                            estimated_join_rows=stats["estimated_join_rows"],
                            multiplication_factor=stats["multiplication_factor"],
                            large_join_warning=stats["large_join_warning"],
                            coverage_status=cov,
                            confirmation_status="unverified",
                            evidence=(
                                f"Inferred  - unmatched rows L/R {stats['unmatched_rows']}/{stats['right_unmatched_rows']}, "
                                f"distinct non-null keys {stats['unmatched_distinct']}/{stats['right_unmatched_distinct']}. "
                                f"Value-set overlap: {stats['matched_distinct']}/{stats['left_distinct']} "
                                f"distinct ({stats['inclusion_ratio']:.0%}); est. join {stats['estimated_join_rows']:,} rows"
                            ),
                        )
                    )
                    if len(inclusions) >= 40:
                        break
                if len(inclusions) >= 40:
                    break
            if len(inclusions) >= 40:
                break

    inclusions.sort(key=lambda r: (
        r.left_col.casefold() != r.right_col.casefold(), not r.type_compatible,
        r.cardinality == "many_to_many", -r.inclusion_ratio, -r.matched_distinct,
    ))
    any_partial |= len(inclusions) >= 40 or not exact
    cov_note = (
        "Partial / bounded scope: candidate keys and inclusions reflect inspected rows only."
        if any_partial
        else "Evaluated across full inspected accessible region rows."
    )
    if omitted:
        cov_note += f" {omitted} target(s) omitted by the table budget."
    budget_note = f"Bounded discovery: up to {max_tables} tables and {row_budget:,} rows/region. First 12 eligible fields each side, up to 40 inferred links."
    if exact:
        budget_note = "Selected scope, all column types, positive overlaps, up to 40 directed links. Keys/FD bounded."
    budget_note += (f" Tables {len(nodes)}, rows {sum(n.row_count for n in nodes)}, "
                    f"tokens {token_count}, pairs checked {pair_count}, pending {pending}, restricted {excluded}.")
    return RelationalDiscoveryReport(
        tables=tuple(nodes),
        keys=tuple(all_keys),
        inclusions=tuple(inclusions),
        functional_deps=tuple(all_fds),
        coverage_note=cov_note,
        budget_note=budget_note,
    )
