"""Vectorized Polars profiling, mixed-type analysis, exact duplicate detection, and Decimal oracles."""
from decimal import Context, Decimal, InvalidOperation, localcontext
from typing import Any

from src.profiling import WELFORD_CONTEXT, display_decimal, quantile
from src.v2.ingest import CanonicalBatch


def _decimal_welford_stats(raw_values: list[str]) -> tuple[object, object, object, object, int, int]:
    """Compute 64-digit Decimal Welford mean/variance + exact type-7 IQR/MAD over Decimal values."""
    decs: list[Decimal] = []
    n = 0
    mean = Decimal(0)
    m2 = Decimal(0)
    with localcontext(WELFORD_CONTEXT):
        for s in raw_values:
            try:
                d = Decimal(s)
            except (InvalidOperation, TypeError):
                continue
            if not d.is_finite():
                continue
            decs.append(d)
            n += 1
            delta = d - mean
            mean += delta / n
            m2 += delta * (d - mean)
    if n < 2:
        return None, None, None, None, 0, 0
    decs.sort()
    q1 = quantile(decs, ".25")
    q3 = quantile(decs, ".75")
    iqr = q3 - q1
    med = quantile(decs, ".5")
    abs_devs = sorted(abs(v - med) for v in decs)
    mad = quantile(abs_devs, ".5")
    lower = q1 - Decimal("1.5") * iqr
    upper = q3 + Decimal("1.5") * iqr
    iqr_flags = sum(v < lower or v > upper for v in decs)
    mad_flags = (
        sum(Decimal("0.67449") * abs(v - med) > Decimal("3.5") * mad for v in decs)
        if mad
        else 0
    )
    return (
        display_decimal(mean),
        display_decimal(m2 / (n - 1)),
        display_decimal(iqr),
        display_decimal(mad),
        iqr_flags,
        mad_flags,
    )


class PolarsEngine:
    """Vectorized offline Polars transformation and quality profiling engine."""

    @staticmethod
    def batch_to_dataframe(
        batch: CanonicalBatch,
        left_col: int = 1,
        right_col: int | None = None,
        column_names: list[str] | None = None,
    ) -> Any:
        """Convert a CanonicalBatch directly into a Polars DataFrame without JSON/SQLite roundtrips."""
        import polars as pl

        if right_col is None:
            right_col = max(batch.cols, default=1)
        width = max(0, right_col - left_col + 1)
        if width == 0:
            return pl.DataFrame()
        names = column_names if (column_names and len(column_names) == width) else [
            f"C{i:03}" for i in range(1, width + 1)
        ]
        n_rows = batch.row_count
        cols_str: dict[str, list[str | None]] = {name: [None] * n_rows for name in names}
        cols_kind: dict[str, list[str | None]] = {f"__kind_{name}": [None] * n_rows for name in names}
        row_nums = batch.row_numbers
        b_cols = batch.cols
        b_kinds = batch.kinds
        b_vals = batch.values
        b_raw = batch.raw_values

        for r_idx, (start, end) in enumerate(batch.row_slices):
            for c_pos in range(start, end):
                col = b_cols[c_pos]
                if left_col <= col <= right_col:
                    rel = col - left_col
                    name = names[rel]
                    k = b_kinds[c_pos]
                    cols_kind[f"__kind_{name}"][r_idx] = k
                    if k == "blank":
                        cols_str[name][r_idx] = None
                    elif k == "text":
                        cols_str[name][r_idx] = "" if b_vals[c_pos] is None else str(b_vals[c_pos])
                    elif b_raw[c_pos] is not None:
                        cols_str[name][r_idx] = b_raw[c_pos]
                    elif b_vals[c_pos] is not None:
                        cols_str[name][r_idx] = str(b_vals[c_pos])

        data: dict[str, Any] = {"_source_row": pl.Series("_source_row", row_nums, dtype=pl.Int64)}
        for name in names:
            data[name] = pl.Series(name, cols_str[name], dtype=pl.String)
            data[f"__kind_{name}"] = pl.Series(f"__kind_{name}", cols_kind[f"__kind_{name}"], dtype=pl.String)
        return pl.DataFrame(data)

    @staticmethod
    def profile_dataframe(
        df: Any,
        value_cols: list[str] | None = None,
        min_group: int = 10,
    ) -> dict[str, object]:
        """Run vectorized LazyFrame column profiling, exact duplicates, and mixed-type detection."""
        import polars as pl

        if df.height == 0:
            return {"row_count": 0, "duplicate_rows": 0, "columns": {}}

        cols = value_cols or [c for c in df.columns if not c.startswith("_source_row") and not c.startswith("__kind_")]
        n_rows = df.height

        # Exact duplicate detection on authorized value columns via streaming LazyFrame
        distinct_rows = df.lazy().select(cols).unique().select(pl.len()).collect().item()
        duplicate_rows = n_rows - int(distinct_rows)

        col_profiles: dict[str, dict[str, object]] = {}
        for col in cols:
            s = df.get_column(col)
            kind_col = f"__kind_{col}"
            if s.dtype == pl.String:
                missing_mask = s.is_null() | (s.str.strip_chars() == "")
            else:
                missing_mask = s.is_null()
            missing_count = int(missing_mask.sum())
            observed_count = n_rows - missing_count

            # Distinct count on non-missing observations
            non_missing = s.filter(~missing_mask)
            distinct_count = int(non_missing.n_unique()) if observed_count > 0 else 0

            # Mixed-type and invalid-value detection from __kind_* metadata if present
            kind_counts: dict[str, int] = {}
            invalid_count = 0
            if kind_col in df.columns:
                kc = df.filter(~missing_mask).group_by(kind_col).len()
                for row in kc.iter_rows():
                    k_label = str(row[0])
                    cnt = int(row[1])
                    kind_counts[k_label] = cnt
                    if k_label in ("unknown", "unsupported", "unavailable", "error"):
                        invalid_count += cnt
            else:
                kind_counts[str(s.dtype)] = observed_count

            # Numeric summary with float64 safety guard -> 64-digit Decimal oracle when needed
            numeric_stats = None
            is_homogeneous_num = (
                observed_count >= min_group
                and len(kind_counts) == 1
                and next(iter(kind_counts)) in ("number", "percent")
                and (missing_count == 0 or missing_count >= min_group)
            )
            if is_homogeneous_num and s.dtype in (pl.Int64, pl.Int32, pl.Float64, pl.String):
                raw_strs = non_missing.to_list() if s.dtype == pl.String else [str(v) for v in non_missing.to_list()]
                # Use Decimal oracle whenever any string exceeds 15 significant digits or >1e12 magnitude
                needs_decimal = any(
                    len(str(v).replace("-", "").replace(".", "").lstrip("0")) > 14
                    for v in raw_strs[:256]
                )
                if not needs_decimal:
                    try:
                        f_series = non_missing.cast(pl.Float64)
                        f_min = float(f_series.min())
                        f_max = float(f_series.max())
                        if abs(f_max) > 1e12 or abs(f_min) > 1e12:
                            needs_decimal = True
                        else:
                            q1 = float(f_series.quantile(0.25, interpolation="linear"))
                            q3 = float(f_series.quantile(0.75, interpolation="linear"))
                            med = float(f_series.median())
                            iqr = q3 - q1
                            mad = float((f_series - med).abs().median())
                            mean_v = float(f_series.mean())
                            var_v = float(f_series.var(ddof=1))
                            numeric_stats = {
                                "method": "polars_vectorized",
                                "mean": mean_v,
                                "sample_variance": var_v,
                                "iqr": iqr,
                                "mad": mad,
                            }
                    except Exception:
                        needs_decimal = True
                if needs_decimal or numeric_stats is None:
                    d_mean, d_var, d_iqr, d_mad, iqr_fl, mad_fl = _decimal_welford_stats(
                        [str(v) for v in raw_strs]
                    )
                    numeric_stats = {
                        "method": "decimal_64_oracle",
                        "mean": d_mean,
                        "sample_variance": d_var,
                        "iqr": d_iqr,
                        "mad": d_mad,
                        "iqr_flags": iqr_fl,
                        "mad_flags": mad_fl,
                    }

            col_profiles[col] = {
                "observed_count": observed_count,
                "missing_count": missing_count,
                "missing_rate": round(missing_count / n_rows, 12),
                "distinct_count": distinct_count,
                "uniqueness": round(distinct_count / observed_count, 12) if observed_count else None,
                "kind_distribution": kind_counts,
                "is_mixed_type": len(kind_counts) > 1,
                "invalid_count": invalid_count,
                "numeric_stats": numeric_stats,
            }

        return {
            "row_count": n_rows,
            "duplicate_rows": duplicate_rows,
            "columns": col_profiles,
        }

    @staticmethod
    def schema_introspection(df: Any) -> list[tuple[str, str]]:
        return [(name, str(dtype)) for name, dtype in df.schema.items() if not name.startswith("__kind_")]

    @staticmethod
    def bounded_preview(df: Any, max_rows: int = 20) -> list[dict[str, object]]:
        cols = [c for c in df.columns if not c.startswith("__kind_")]
        return df.select(cols).head(max(1, min(100, max_rows))).to_dicts()

    @staticmethod
    def merge_numeric_column_chunk(col_obj: Any, raw_strs: list[str]) -> None:
        """Vectorized Polars Welford merge (exact 64-digit Decimal fallback for >13 digits / >1e11 / scientific)."""
        import polars as pl

        m = len(raw_strs)
        if m == 0:
            return

        # 1. Exact deterministic Random(0) reservoir sampling (only convert hits!)
        sample = col_obj.sample
        limit = col_obj.limits.sample
        rng = col_obj.rng
        base_n = col_obj.n
        for i, rv in enumerate(raw_strs):
            cur_n = base_n + i + 1
            if len(sample) < limit:
                sample.append(Decimal(rv))
            elif (slot := rng.randrange(cur_n)) < limit:
                sample[slot] = Decimal(rv)

        # 2. Vectorized Float64 stats via Polars when <=13 ASCII chars without exponent & bounded magnitude
        use_polars = m >= 64
        if use_polars:
            for rv in raw_strs:
                if len(rv) > 13 or "e" in rv or "E" in rv:
                    use_polars = False
                    break

        if use_polars:
            s = pl.Series(raw_strs, dtype=pl.String).cast(pl.Float64)
            f_min = float(s.min())
            f_max = float(s.max())
            if abs(f_min) <= 1e11 and abs(f_max) <= 1e11:
                chunk_mean_f = float(s.mean())
                chunk_m2_f = float(((s - chunk_mean_f) ** 2).sum())
                ctx = WELFORD_CONTEXT
                n_a = col_obj.n
                n_b = m
                d_mean_b = Decimal(repr(chunk_mean_f))
                d_m2_b = Decimal(repr(chunk_m2_f))
                if n_a == 0:
                    col_obj.n = n_b
                    col_obj.mean = d_mean_b
                    col_obj.m2 = d_m2_b
                else:
                    total_n = n_a + n_b
                    delta = ctx.subtract(d_mean_b, col_obj.mean)
                    d_nb = Decimal(n_b)
                    d_tot = Decimal(total_n)
                    col_obj.mean = ctx.add(col_obj.mean, ctx.divide(ctx.multiply(delta, d_nb), d_tot))
                    corr = ctx.divide(
                        ctx.multiply(ctx.multiply(delta, delta), Decimal(n_a * n_b)),
                        d_tot,
                    )
                    col_obj.m2 = ctx.add(ctx.add(col_obj.m2, d_m2_b), corr)
                    col_obj.n = total_n
                return

        # 3. Exact 64-digit Decimal per-element fallback for high-precision / extreme-magnitude series
        ctx = WELFORD_CONTEXT
        n = col_obj.n
        mean = col_obj.mean
        m2 = col_obj.m2
        for rv in raw_strs:
            val = Decimal(rv)
            n += 1
            delta = ctx.subtract(val, mean)
            mean = ctx.add(mean, ctx.divide(delta, Decimal(n)))
            m2 = ctx.add(m2, ctx.multiply(delta, ctx.subtract(val, mean)))
        col_obj.n = n
        col_obj.mean = mean
        col_obj.m2 = m2
