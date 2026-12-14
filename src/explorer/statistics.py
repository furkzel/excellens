"""Adaptive, numerically stable, domain-independent statistical profiling engine."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
import math
import re
import threading
from typing import Any

from src.security import AuditError

from .models import CellInfo
from .session import RegionDataset

_MISSING_STATES = frozenset({"empty", "empty_string", "placeholder_text", "missing_formula_cache", "excel_error", "conversion_failed", "uninspected", "restricted"})


@dataclass(frozen=True, slots=True)
class NumericStats:
    """Numerically stable descriptive statistics with explicit sample vs population distinction."""

    n: int
    mean: float | None
    median: float | None
    sample_variance: float | None
    sample_std: float | None
    pop_variance: float | None
    pop_std: float | None
    q05: float | None
    q25: float | None
    q50: float | None
    q75: float | None
    q95: float | None
    iqr: float | None
    mad: float | None
    minimum: float | None
    maximum: float | None
    skewness: float | None
    excess_kurtosis: float | None
    coeff_of_variation: float | None
    iqr_outlier_count: int
    mad_outlier_count: int
    histogram_bins: tuple[tuple[float, float, int], ...] = ()
    notes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CategoricalStats:
    """Bounded categorical frequency, entropy, and concentration summary."""

    cardinality: int
    top_categories: tuple[tuple[str, int, float], ...]
    rare_count: int
    shannon_entropy: float | None
    top1_share: float | None
    top3_share: float | None
    hhi_concentration: float | None
    placeholder_count: int
    case_whitespace_variants: int
    truncated: bool = False


@dataclass(frozen=True, slots=True)
class TemporalStats:
    """Observed temporal coverage, interval distribution, and candidate gaps."""

    earliest_iso: str | None
    latest_iso: str | None
    span_days: int | None
    unique_dates: int
    repeated_dates: int
    top_dates: tuple[tuple[str, int], ...]
    bucket_counts: tuple[tuple[str, int], ...]
    median_gap_days: float | None
    min_gap_days: int | None
    max_gap_days: int | None
    candidate_gaps: tuple[tuple[str, str, int], ...]
    note: str = ""


@dataclass(frozen=True, slots=True)
class TextIdentifierStats:
    """Lexical pattern, length distribution, leading-zero, and conservative similarity summary."""

    min_len: int | None
    max_len: int | None
    mean_len: float | None
    length_bins: tuple[tuple[str, int], ...]
    top_values: tuple[tuple[str, int], ...]
    lexical_patterns: tuple[tuple[str, int], ...]
    uniqueness_ratio: float | None
    leading_zero_count: int
    identifier_candidate: bool
    case_ws_variations: int
    similarity_candidates: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class ColumnStatProfile:
    """Unified column profile pairing general metrics with applicable typed summaries only."""

    col_index: int
    header: str
    total_rows: int
    valid_count: int
    missing_count: int
    distinct_count: int
    duplicate_count: int
    count_mode: str  # "exact" | "bounded"
    dominant_type: str
    type_distribution: tuple[tuple[str, int], ...]
    format_consistency: float | None
    min_display: str | None
    max_display: str | None
    is_mixed_type: bool
    semantic_role: str
    semantic_role_source: str  # "inferred" | "user_override"
    value_state_counts: tuple[tuple[str, int], ...]
    coverage_status: str
    numeric: NumericStats | None = None
    categorical: CategoricalStats | None = None
    temporal: TemporalStats | None = None
    text: TextIdentifierStats | None = None


@dataclass(frozen=True, slots=True)
class RegionProfileReport:
    """Complete adaptive statistical profile for a projected RegionDataset."""

    sheet_name: str
    region_id: str
    region_name: str
    cell_range: str
    projection_mode: str
    row_count: int
    col_count: int
    coverage_status: str
    scope_truncated: bool
    columns: tuple[ColumnStatProfile, ...]
    matrix_row_col_summary: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class MultivariateReport:
    """On-demand multivariate correlation, missingness, scatter, and categorical association report."""

    numeric_cols: tuple[str, ...]
    pearson_matrix: tuple[tuple[float | None, ...], ...]
    spearman_matrix: tuple[tuple[float | None, ...], ...]
    pairwise_counts: tuple[tuple[int, ...], ...]
    missingness_cols: tuple[str, ...]
    missingness_rates: tuple[float, ...]
    co_missing_matrix: tuple[tuple[int, ...], ...]
    categorical_associations: tuple[tuple[str, str, float, int], ...]  # (col_a, col_b, cramers_v, n)
    scatter_pairs: dict[tuple[str, str], tuple[tuple[float, float], ...]]
    disclosures: tuple[str, ...]


def _extract_numeric(cell: CellInfo) -> float | None:
    if cell.value_state in _MISSING_STATES:
        return None
    if cell.formula is not None and not cell.has_cached_value:
        return None
    if isinstance(cell.value, bool):
        return None
    if isinstance(cell.value, (int, float)):
        val = float(cell.value)
        return val if math.isfinite(val) else None
    from decimal import Decimal

    if isinstance(cell.value, Decimal):
        val = float(cell.value)
        return val if math.isfinite(val) else None
    if cell.kind in ("number", "percent", "currency") and cell.raw_value is not None:
        try:
            val = float(cell.raw_value)
            return val if math.isfinite(val) else None
        except ValueError:
            return None
    return None


def _extract_date(cell: CellInfo) -> date | None:
    if cell.value_state in _MISSING_STATES:
        return None
    if isinstance(cell.value, datetime):
        return cell.value.date()
    if isinstance(cell.value, date):
        return cell.value
    return None


def _quantile_sorted(sorted_vals: list[float], p: float) -> float:
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    pos = p * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_vals[lo]
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _compute_numeric_stats(values: list[float]) -> NumericStats:
    n = len(values)
    if n == 0:
        return NumericStats(
            n=0, mean=None, median=None, sample_variance=None, sample_std=None,
            pop_variance=None, pop_std=None, q05=None, q25=None, q50=None, q75=None, q95=None,
            iqr=None, mad=None, minimum=None, maximum=None, skewness=None,
            excess_kurtosis=None, coeff_of_variation=None, iqr_outlier_count=0,
            mad_outlier_count=0, notes=("No valid numeric observations.",),
        )

    notes: list[str] = []
    # Welford / online mean & variance
    mean = 0.0
    m2 = 0.0
    for idx, x in enumerate(values, start=1):
        delta = x - mean
        mean += delta / idx
        m2 += delta * (x - mean)

    pop_var = m2 / n
    pop_std = math.sqrt(max(0.0, pop_var))
    sample_var = (m2 / (n - 1)) if n >= 2 else None
    sample_std = math.sqrt(max(0.0, sample_var)) if sample_var is not None else None

    sv = sorted(values)
    vmin, vmax = sv[0], sv[-1]
    q05 = _quantile_sorted(sv, 0.05)
    q25 = _quantile_sorted(sv, 0.25)
    q50 = _quantile_sorted(sv, 0.50)
    q75 = _quantile_sorted(sv, 0.75)
    q95 = _quantile_sorted(sv, 0.95)
    iqr = q75 - q25

    abs_devs = sorted(abs(x - q50) for x in sv)
    mad = _quantile_sorted(abs_devs, 0.50)

    # Skewness & excess kurtosis (adjusted Fisher-Pearson when n>=3 / n>=4 and std>0)
    skew: float | None = None
    kurt: float | None = None
    if pop_std > 1e-15 and n >= 3:
        m3 = sum(((x - mean) / pop_std) ** 3 for x in values) / n
        skew = (math.sqrt(n * (n - 1)) / (n - 2)) * m3
    elif n < 3:
        notes.append("Skewness requires at least 3 observations.")
    else:
        notes.append("Constant numeric column (zero variance); skewness and kurtosis undefined.")

    if pop_std > 1e-15 and n >= 4:
        m4 = sum(((x - mean) / pop_std) ** 4 for x in values) / n
        kurt = ((n - 1) / ((n - 2) * (n - 3))) * ((n + 1) * (m4 - 3.0) + 6.0)
    elif n < 4 and pop_std > 1e-15:
        notes.append("Excess kurtosis requires at least 4 observations.")

    cv: float | None = None
    if sample_std is not None and abs(mean) > 1e-12:
        if vmin < 0 < vmax:
            notes.append("Coefficient of variation omitted/flagged: values cross zero.")
        else:
            cv = sample_std / abs(mean)

    # Outlier candidates (never treated as confirmed errors)
    iqr_outliers = 0
    if iqr > 1e-15:
        lo_f = q25 - 1.5 * iqr
        hi_f = q75 + 1.5 * iqr
        iqr_outliers = sum(1 for x in sv if x < lo_f or x > hi_f)

    mad_outliers = 0
    scaled_mad = mad * 1.4826
    if scaled_mad > 1e-15:
        mad_outliers = sum(1 for x in sv if abs(x - q50) / scaled_mad > 3.5)

    # Histogram (up to 16 bins via Freedman-Diaconis / Sturges fallback)
    bins_out: list[tuple[float, float, int]] = []
    if vmax > vmin:
        n_bins = max(5, min(16, int(math.ceil(math.log2(n) + 1))))
        width = (vmax - vmin) / n_bins
        counts = [0] * n_bins
        for x in sv:
            b = min(n_bins - 1, max(0, int((x - vmin) / width)))
            counts[b] += 1
        for bi, cnt in enumerate(counts):
            b_lo = vmin + bi * width
            b_hi = vmin + (bi + 1) * width if bi < n_bins - 1 else vmax
            bins_out.append((b_lo, b_hi, cnt))
    else:
        bins_out.append((vmin, vmax, n))

    return NumericStats(
        n=n,
        mean=mean,
        median=q50,
        sample_variance=sample_var,
        sample_std=sample_std,
        pop_variance=pop_var,
        pop_std=pop_std,
        q05=q05,
        q25=q25,
        q50=q50,
        q75=q75,
        q95=q95,
        iqr=iqr,
        mad=mad,
        minimum=vmin,
        maximum=vmax,
        skewness=skew,
        excess_kurtosis=kurt,
        coeff_of_variation=cv,
        iqr_outlier_count=iqr_outliers,
        mad_outlier_count=mad_outliers,
        histogram_bins=tuple(bins_out),
        notes=tuple(notes),
    )


def _compute_categorical_stats(displays: list[str], placeholder_cnt: int) -> CategoricalStats:
    total = len(displays)
    counts = Counter(displays)
    card = len(counts)
    top_items = tuple((k, c, (c / total) if total else 0.0) for k, c in counts.most_common(15))
    rare = sum(1 for c in counts.values() if c == 1 or (total >= 20 and c / total < 0.01))

    entropy: float | None = None
    hhi: float | None = None
    top1: float | None = None
    top3: float | None = None
    if total > 0 and card > 0:
        entropy = -sum((c / total) * math.log2(c / total) for c in counts.values() if c > 0)
        hhi = sum((c / total) ** 2 for c in counts.values())
        mc = counts.most_common(3)
        top1 = mc[0][1] / total
        top3 = sum(x[1] for x in mc) / total

    norm_groups: dict[str, set[str]] = {}
    for k in list(counts.keys())[:2000]:
        nk = " ".join(k.split()).casefold()
        norm_groups.setdefault(nk, set()).add(k)
    variants = sum(len(vs) - 1 for vs in norm_groups.values() if len(vs) > 1)

    return CategoricalStats(
        cardinality=card,
        top_categories=top_items,
        rare_count=rare,
        shannon_entropy=entropy,
        top1_share=top1,
        top3_share=top3,
        hhi_concentration=hhi,
        placeholder_count=placeholder_cnt,
        case_whitespace_variants=variants,
        truncated=card > 15,
    )


def _compute_temporal_stats(dates: list[date]) -> TemporalStats:
    if not dates:
        return TemporalStats(
            earliest_iso=None, latest_iso=None, span_days=None, unique_dates=0,
            repeated_dates=0, top_dates=(), bucket_counts=(), median_gap_days=None,
            min_gap_days=None, max_gap_days=None, candidate_gaps=(),
            note="No valid date observations.",
        )
    s_dates = sorted(dates)
    earliest = s_dates[0]
    latest = s_dates[-1]
    span = (latest - earliest).days
    d_counts = Counter(d.isoformat() for d in s_dates)
    unique_cnt = len(d_counts)
    rep_cnt = sum(1 for c in d_counts.values() if c > 1)
    top_d = tuple(d_counts.most_common(10))

    uniq_sorted = sorted(set(s_dates))
    gaps = [(uniq_sorted[i + 1] - uniq_sorted[i]).days for i in range(len(uniq_sorted) - 1)]
    med_gap: float | None = None
    min_gap: int | None = None
    max_gap: int | None = None
    cand_gaps: list[tuple[str, str, int]] = []
    if gaps:
        sg = sorted(gaps)
        med_gap = _quantile_sorted([float(g) for g in sg], 0.5)
        min_gap = sg[0]
        max_gap = sg[-1]
        thresh = max(2.0, (med_gap or 1.0) * 2.5)
        for i, g in enumerate(gaps):
            if g > thresh:
                cand_gaps.append((uniq_sorted[i].isoformat(), uniq_sorted[i + 1].isoformat(), g))

    # Observed bucket distribution based solely on observed span
    if span > 730:
        b_counts = Counter(d.strftime("%Y") for d in s_dates)
        b_note = "Grouped by observed calendar year (span > 2 years); no expected frequency assumed."
    elif span > 60:
        b_counts = Counter(d.strftime("%Y-%m") for d in s_dates)
        b_note = "Grouped by observed year-month; no expected frequency assumed."
    else:
        b_counts = Counter(d.isoformat() for d in s_dates)
        b_note = "Grouped by observed calendar date; no expected frequency assumed."

    return TemporalStats(
        earliest_iso=earliest.isoformat(),
        latest_iso=latest.isoformat(),
        span_days=span,
        unique_dates=unique_cnt,
        repeated_dates=rep_cnt,
        top_dates=top_d,
        bucket_counts=tuple(sorted(b_counts.items())[:24]),
        median_gap_days=med_gap,
        min_gap_days=min_gap,
        max_gap_days=max_gap,
        candidate_gaps=tuple(cand_gaps[:12]),
        note=b_note,
    )


def _lexical_mask(s: str) -> str:
    out: list[str] = []
    for ch in s[:40]:
        if ch.isdigit():
            out.append("9")
        elif ch.isalpha():
            out.append("A" if ch.isupper() else "a")
        else:
            out.append(ch)
    return "".join(out)


def _compute_text_stats(texts: list[str], total_valid: int) -> TextIdentifierStats:
    if not texts:
        return TextIdentifierStats(
            min_len=None, max_len=None, mean_len=None, length_bins=(),
            top_values=(), lexical_patterns=(), uniqueness_ratio=None,
            leading_zero_count=0, identifier_candidate=False,
            case_ws_variations=0, similarity_candidates=(),
        )
    lens = [len(t) for t in texts]
    min_l, max_l = min(lens), max(lens)
    mean_l = sum(lens) / len(lens)

    len_bins = Counter()
    for ln in lens:
        if ln <= 4:
            len_bins["1-4"] += 1
        elif ln <= 12:
            len_bins["5-12"] += 1
        elif ln <= 32:
            len_bins["13-32"] += 1
        else:
            len_bins["33+"] += 1

    counts = Counter(texts)
    top_v = tuple(counts.most_common(10))
    patterns = Counter(_lexical_mask(t) for t in texts[:5000])
    leading_zero = sum(1 for t in texts if len(t) >= 2 and t[0] == "0" and t.isdigit())
    uniq_ratio = len(counts) / max(1, total_valid)
    id_cand = bool(
        total_valid >= 5
        and uniq_ratio >= 0.90
        and max_l <= 64
        and not any(" " in t.strip() and len(t) > 28 for t in texts[:100])
    )

    norm_map: dict[str, list[str]] = {}
    for val in list(counts.keys())[:1000]:
        nk = " ".join(val.split()).casefold()
        norm_map.setdefault(nk, []).append(val)
    ws_vars = sum(len(vs) - 1 for vs in norm_map.values() if len(vs) > 1)
    sim_pairs = [(vs[0], vs[1]) for vs in norm_map.values() if len(vs) > 1][:10]

    return TextIdentifierStats(
        min_len=min_l,
        max_len=max_l,
        mean_len=round(mean_l, 2),
        length_bins=tuple(sorted(len_bins.items())),
        top_values=top_v,
        lexical_patterns=tuple(patterns.most_common(8)),
        uniqueness_ratio=round(uniq_ratio, 4),
        leading_zero_count=leading_zero,
        identifier_candidate=id_cand,
        case_ws_variations=ws_vars,
        similarity_candidates=tuple(sim_pairs),
    )


def infer_semantic_role(
    *,
    dominant_type: str,
    valid_count: int,
    distinct_count: int,
    mean_text_len: float | None,
    has_leading_zeros: bool,
    region_kind: str,
) -> str:
    """Deterministic domain-independent candidate role inference without industry assumptions."""
    if valid_count == 0:
        return "other_unknown"
    if region_kind == "parameter_region":
        return "parameter"
    uniq_ratio = distinct_count / max(1, valid_count)
    if dominant_type == "boolean":
        return "boolean"
    if dominant_type == "date":
        return "date"
    if dominant_type == "number":
        if has_leading_zeros:
            return "identifier"
        if valid_count >= 10 and uniq_ratio >= 0.95 and distinct_count >= 10:
            # Integers / sequential IDs stay conservative unless clearly ID-like, otherwise numeric_measure
            return "numeric_measure"
        return "numeric_measure"
    if dominant_type == "text":
        if valid_count >= 5 and uniq_ratio >= 0.90 and (mean_text_len is None or mean_text_len <= 48):
            return "identifier"
        if distinct_count <= 50 or (valid_count >= 20 and uniq_ratio <= 0.35):
            return "category"
        if mean_text_len is not None and mean_text_len >= 40:
            return "free_text"
        return "category" if uniq_ratio < 0.6 else "free_text"
    return "other_unknown"


def profile_dataset(
    dataset: RegionDataset,
    *,
    role_overrides: dict[tuple[str, str, str], str] | None = None,
    cancel_event: threading.Event | None = None,
) -> RegionProfileReport:
    """Compute adaptive general and type-appropriate statistical profiles for a RegionDataset."""
    n_rows = len(dataset.rows)
    n_cols = len(dataset.headers)
    cols_out: list[ColumnStatProfile] = []

    for c_idx in range(n_cols):
        if cancel_event and cancel_event.is_set():
            raise AuditError("cancelled", 130)
        hdr = dataset.headers[c_idx]
        type_cnt: Counter[str] = Counter()
        state_cnt: Counter[str] = Counter()
        fmt_cnt: Counter[str] = Counter()
        num_vals: list[float] = []
        date_vals: list[date] = []
        text_vals: list[str] = []
        valid_displays: list[str] = []
        valid_cnt = 0
        missing_cnt = 0
        placeholder_cnt = 0
        leading_zero_num_txt = False

        for r_tuple in dataset.rows:
            cell = r_tuple[c_idx]
            state_cnt[cell.value_state] += 1
            if cell.value_state == "placeholder_text":
                placeholder_cnt += 1
            if cell.value_state in _MISSING_STATES:
                missing_cnt += 1
                continue

            valid_cnt += 1
            valid_displays.append(cell.display)
            if cell.number_format:
                fmt_cnt[cell.number_format] += 1

            nv = _extract_numeric(cell)
            dv = _extract_date(cell)
            if dv is not None:
                type_cnt["date"] += 1
                date_vals.append(dv)
            elif nv is not None:
                type_cnt["number"] += 1
                num_vals.append(nv)
            elif isinstance(cell.value, bool) or cell.kind == "boolean":
                type_cnt["boolean"] += 1
            else:
                type_cnt["text"] += 1
                txt = cell.display
                text_vals.append(txt)
                if len(txt) >= 2 and txt[0] == "0" and txt.isdigit():
                    leading_zero_num_txt = True

        dom_type = type_cnt.most_common(1)[0][0] if type_cnt else "empty"
        is_mixed = len(type_cnt) > 1

        distinct_set = set(valid_displays)
        distinct_cnt = len(distinct_set)
        dup_cnt = max(0, valid_cnt - distinct_cnt)
        fmt_cons = (fmt_cnt.most_common(1)[0][1] / max(1, sum(fmt_cnt.values()))) if fmt_cnt else None

        num_stats = _compute_numeric_stats(num_vals) if (dom_type == "number" or (len(num_vals) >= 3 and len(num_vals) >= valid_cnt * 0.5)) else None
        temp_stats = _compute_temporal_stats(date_vals) if (dom_type == "date" or (len(date_vals) >= 3 and len(date_vals) >= valid_cnt * 0.5)) else None
        txt_stats = _compute_text_stats(text_vals, valid_cnt) if (dom_type == "text" or len(text_vals) >= max(3, valid_cnt * 0.5)) else None
        cat_stats = (
            _compute_categorical_stats(valid_displays, placeholder_cnt)
            if (dom_type in ("text", "boolean") or (distinct_cnt <= 50 and valid_cnt >= 2))
            else None
        )

        min_disp: str | None = None
        max_disp: str | None = None
        if num_stats and num_stats.minimum is not None and num_stats.maximum is not None:
            min_disp = f"{num_stats.minimum:g}"
            max_disp = f"{num_stats.maximum:g}"
        elif temp_stats and temp_stats.earliest_iso and temp_stats.latest_iso:
            min_disp = temp_stats.earliest_iso
            max_disp = temp_stats.latest_iso
        elif valid_displays:
            min_disp = min(valid_displays)
            max_disp = max(valid_displays)

        ov_key = (dataset.sheet_name, dataset.region_id, hdr)
        if role_overrides and ov_key in role_overrides:
            sem_role = role_overrides[ov_key]
            sem_src = "user_override"
        else:
            sem_role = infer_semantic_role(
                dominant_type=dom_type,
                valid_count=valid_cnt,
                distinct_count=distinct_cnt,
                mean_text_len=txt_stats.mean_len if txt_stats else None,
                has_leading_zeros=leading_zero_num_txt,
                region_kind=dataset.detected_kind,
            )
            sem_src = "inferred"

        cols_out.append(
            ColumnStatProfile(
                col_index=dataset.col_indices[c_idx] if c_idx < len(dataset.col_indices) else (c_idx + 1),
                header=hdr,
                total_rows=n_rows,
                valid_count=valid_cnt,
                missing_count=missing_cnt,
                distinct_count=distinct_cnt,
                duplicate_count=dup_cnt,
                count_mode="bounded" if dataset.scope_truncated else "exact",
                dominant_type=dom_type,
                type_distribution=tuple(sorted(type_cnt.items())),
                format_consistency=round(fmt_cons, 4) if fmt_cons is not None else None,
                min_display=min_disp,
                max_display=max_disp,
                is_mixed_type=is_mixed,
                semantic_role=sem_role,
                semantic_role_source=sem_src,
                value_state_counts=tuple(sorted(state_cnt.items())),
                coverage_status=dataset.coverage_status,
                numeric=num_stats,
                categorical=cat_stats,
                temporal=temp_stats,
                text=txt_stats,
            )
        )

    matrix_summary: dict[str, Any] | None = None
    if dataset.projection_mode == "matrix_preserving" and n_rows > 0 and n_cols > 1:
        row_totals: list[tuple[str, float]] = []
        col_totals: list[float] = [0.0] * (n_cols - 1)
        for r_tuple in dataset.rows[:500]:
            lbl = r_tuple[0].display or f"Row {r_tuple[0].row}"
            r_sum = 0.0
            for j in range(1, n_cols):
                nv = _extract_numeric(r_tuple[j])
                if nv is not None:
                    r_sum += nv
                    col_totals[j - 1] += nv
            row_totals.append((lbl, r_sum))
        matrix_summary = {
            "row_profiles": row_totals[:25],
            "col_profiles": [(dataset.headers[j], col_totals[j - 1]) for j in range(1, n_cols)],
        }

    return RegionProfileReport(
        sheet_name=dataset.sheet_name,
        region_id=dataset.region_id,
        region_name=dataset.region_name,
        cell_range=dataset.cell_range,
        projection_mode=dataset.projection_mode,
        row_count=n_rows,
        col_count=n_cols,
        coverage_status=dataset.coverage_status,
        scope_truncated=dataset.scope_truncated,
        columns=tuple(cols_out),
        matrix_row_col_summary=matrix_summary,
    )


def _rank_with_ties(vals: list[float]) -> list[float]:
    indexed = sorted(enumerate(vals), key=lambda x: x[1])
    ranks = [0.0] * len(vals)
    i = 0
    while i < len(indexed):
        j = i
        while j + 1 < len(indexed) and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_rank = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_rank
        i = j + 1
    return ranks


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3:
        return None
    # Exact binary scaling avoids underflow and overflow in centered products.
    def centered(values: list[float]) -> list[float]:
        exponent = math.frexp(max(map(abs, values)))[1]
        origin = math.ldexp(values[0], -exponent)
        offsets = [math.ldexp(x, -exponent) - origin for x in values]
        mean = math.fsum(offsets) / n
        return [x - mean for x in offsets]

    a, b = centered(xs), centered(ys)
    scale = math.sqrt(math.sumprod(a, a)) * math.sqrt(math.sumprod(b, b))
    if not scale:
        return None
    return max(-1.0, min(1.0, math.sumprod(a, b) / scale))


def compute_multivariate(
    dataset: RegionDataset,
    profile: RegionProfileReport,
    *,
    cancel_event: threading.Event | None = None,
) -> MultivariateReport:
    """Compute on-demand Pearson, Spearman, missingness matrix, scatter pairs, and Cramér's V."""
    num_indices = [
        i for i, cp in enumerate(profile.columns)
        if cp.dominant_type == "number" and cp.numeric is not None and cp.numeric.n >= 3
    ][:14]
    num_names = tuple(profile.columns[i].header for i in num_indices)
    k = len(num_indices)

    col_nums: list[list[float | None]] = []
    for ci in num_indices:
        col_nums.append([_extract_numeric(r[ci]) for r in dataset.rows])

    p_mat: list[tuple[float | None, ...]] = []
    s_mat: list[tuple[float | None, ...]] = []
    cnt_mat: list[tuple[int, ...]] = []
    scatter: dict[tuple[str, str], tuple[tuple[float, float], ...]] = {}

    for i in range(k):
        if cancel_event and cancel_event.is_set():
            raise AuditError("cancelled", 130)
        p_row: list[float | None] = []
        s_row: list[float | None] = []
        c_row: list[int] = []
        for j in range(k):
            if j < i:
                p_row.append(p_mat[j][i])
                s_row.append(s_mat[j][i])
                c_row.append(cnt_mat[j][i])
                continue
            if cancel_event and cancel_event.is_set():
                raise AuditError("cancelled", 130)
            xs: list[float] = []
            ys: list[float] = []
            for a, b in zip(col_nums[i], col_nums[j]):
                if a is not None and b is not None:
                    xs.append(a)
                    ys.append(b)
            c_row.append(len(xs))
            if i == j:
                diagonal = 1.0 if len(xs) >= 3 and min(xs) != max(xs) else None
                p_row.append(diagonal)
                s_row.append(diagonal)
            else:
                p_val = _pearson(xs, ys)
                s_val = _pearson(_rank_with_ties(xs), _rank_with_ties(ys)) if len(xs) >= 3 else None
                p_row.append(round(p_val, 4) if p_val is not None else None)
                s_row.append(round(s_val, 4) if s_val is not None else None)
                if i < j and len(scatter) < 20 and xs:
                    step = max(1, len(xs) // 1500)
                    scatter[(num_names[i], num_names[j])] = tuple(zip(xs[::step], ys[::step]))[:1500]
        p_mat.append(tuple(p_row))
        s_mat.append(tuple(s_row))
        cnt_mat.append(tuple(c_row))

    # Missingness matrix across up to 20 columns
    miss_indices = list(range(min(20, len(profile.columns))))
    miss_names = tuple(profile.columns[i].header for i in miss_indices)
    n_rows = max(1, len(dataset.rows))
    miss_flags = [[r[ci].value_state in _MISSING_STATES for r in dataset.rows] for ci in miss_indices]
    miss_rates = tuple(round(sum(1 for f in mf if f) / n_rows, 4) for mf in miss_flags)
    co_miss = tuple(
        tuple(
            sum(1 for fa, fb in zip(miss_flags[i], miss_flags[j]) if fa and fb)
            for j in range(len(miss_indices))
        )
        for i in range(len(miss_indices))
    )

    # Categorical association (Cramér's V) for low-cardinality categorical pairs (2 <= k <= 25)
    cat_indices = [
        i for i, cp in enumerate(profile.columns)
        if cp.dominant_type in ("text", "boolean") and 2 <= cp.distinct_count <= 25 and cp.valid_count >= 10
    ][:6]
    cat_assocs: list[tuple[str, str, float, int]] = []
    for ai in range(len(cat_indices)):
        for bi in range(ai + 1, len(cat_indices)):
            ca, cb = cat_indices[ai], cat_indices[bi]
            pairs = [
                (r[ca].display, r[cb].display)
                for r in dataset.rows
                if r[ca].value_state not in _MISSING_STATES and r[cb].value_state not in _MISSING_STATES
            ]
            n_ab = len(pairs)
            if n_ab < 10:
                continue
            ct = Counter(pairs)
            rows_k = Counter(p[0] for p in pairs)
            cols_k = Counter(p[1] for p in pairs)
            r_cnt, c_cnt = len(rows_k), len(cols_k)
            if min(r_cnt, c_cnt) < 2:
                continue
            chi2 = 0.0
            # Unobserved combinations also contribute to Pearson's statistic.
            for rv, row_n in rows_k.items():
                for cv, col_n in cols_k.items():
                    exp = row_n * col_n / n_ab
                    chi2 += ((ct[rv, cv] - exp) ** 2) / exp
            denom = n_ab * (min(r_cnt, c_cnt) - 1)
            v = math.sqrt(chi2 / denom) if denom > 0 else 0.0
            cat_assocs.append((profile.columns[ca].header, profile.columns[cb].header, round(min(1.0, v), 4), n_ab))

    disclosures = (
        "Correlations use pairwise complete numeric observations and average ranks for tied Spearman values.",
        "Zero-variance or insufficient-pair (<3) combinations yield undefined (blank) correlations.",
        "Observed correlation or categorical association is statistical co-variation only, not causation or verified business logic.",
    )
    return MultivariateReport(
        numeric_cols=num_names,
        pearson_matrix=tuple(p_mat),
        spearman_matrix=tuple(s_mat),
        pairwise_counts=tuple(cnt_mat),
        missingness_cols=miss_names,
        missingness_rates=miss_rates,
        co_missing_matrix=co_miss,
        categorical_associations=tuple(cat_assocs),
        scatter_pairs=scatter,
        disclosures=disclosures,
    )
