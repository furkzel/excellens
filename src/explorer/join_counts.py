from collections.abc import Callable, Mapping

Result = dict[str, int | float | str | bool]


def compare_counts(
    left: Mapping[str, int],
    right: Mapping[str, int],
    left_rows: int,
    right_rows: int,
    check: Callable[[], object] | None = None,
) -> tuple[Result, Result]:
    """Compare key counts in both directions using one scan of the smaller mapping.

    Row totals include rows with missing keys. The callback is invoked after
    every 2048 inspected keys and cancels the comparison by raising.
    """
    swapped = len(right) < len(left)
    small, large = (right, left) if swapped else (left, right)

    matched = small_rows = large_rows = 0
    small_duplicates = large_duplicates = inner_rows = 0

    for inspected, (key, small_count) in enumerate(small.items(), 1):
        large_count = large.get(key, 0)
        if large_count:
            matched += 1
            small_rows += small_count
            large_rows += large_count
            small_duplicates += small_count > 1
            large_duplicates += large_count > 1
            inner_rows += small_count * large_count
        if check is not None and inspected % 2048 == 0:
            check()

    left_matched, right_matched = small_rows, large_rows
    left_duplicates, right_duplicates = small_duplicates, large_duplicates
    if swapped:
        left_matched, right_matched = right_matched, left_matched
        left_duplicates, right_duplicates = right_duplicates, left_duplicates

    def summarize(
        left_distinct: int,
        right_distinct: int,
        source_rows: int,
        target_rows: int,
        source_matched: int,
        target_matched: int,
        source_duplicates: int,
        target_duplicates: int,
    ) -> Result:
        unmatched_rows = source_rows - source_matched
        if not matched:
            cardinality = "unmatched"
        else:
            source_side = "many" if source_duplicates else "one"
            target_side = "many" if target_duplicates else "one"
            cardinality = f"{source_side}_to_{target_side}"

        return {
            "left_distinct": left_distinct,
            "right_distinct": right_distinct,
            "matched_distinct": matched,
            "inclusion_ratio": round(matched / max(1, left_distinct), 4),
            "matched_rows": source_matched,
            "unmatched_rows": unmatched_rows,
            "right_unmatched_rows": target_rows - target_matched,
            "unmatched_distinct": left_distinct - matched,
            "right_unmatched_distinct": right_distinct - matched,
            "estimated_left_join_rows": inner_rows + unmatched_rows,
            "cardinality": cardinality,
            "left_duplicate_keys": source_duplicates,
            "right_duplicate_keys": target_duplicates,
            "estimated_join_rows": inner_rows,
            "multiplication_factor": round(inner_rows / max(1, source_rows), 2),
            "large_join_warning": (
                cardinality == "many_to_many"
                and inner_rows > max(10_000, 2 * max(1, source_rows))
            )
            or inner_rows > 100_000,
        }

    forward = summarize(
        len(left),
        len(right),
        left_rows,
        right_rows,
        left_matched,
        right_matched,
        left_duplicates,
        right_duplicates,
    )
    reverse = summarize(
        len(right),
        len(left),
        right_rows,
        left_rows,
        right_matched,
        left_matched,
        right_duplicates,
        left_duplicates,
    )
    return forward, reverse
