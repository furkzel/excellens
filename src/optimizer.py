"""Exact or sampled relational observations and conservative model proposals."""
from collections import Counter, defaultdict
from itertools import combinations
from math import log2

from .intelligence import domain_concept, confidence, conflict, jaccard, tokens

KEY_TYPES = {"identifier", "dimension"}
MEASURE_ROLES = {"numeric_measure", "currency_amount", "percentage_rate"}


def uniqueness(values):
    counts = Counter(value for value in values if value is not None)
    nonnull = counts.total()
    return (len(counts)/nonnull if nonnull else None), nonnull, counts


def inclusion(source, target):
    x, y = set(source), set(target)
    if not x:
        return None, None, 0, "unavailable"
    exact_matches = x & y
    total = source.total()
    matched = sum(source[value] for value in exact_matches)
    if not exact_matches:
        kind = "unmatched"
    else:
        src_many = any(source[key] > 1 for key in exact_matches)
        tgt_many = any(target[key] > 1 for key in exact_matches)
        kind = ("many_to_many" if src_many and tgt_many else "many_to_one" if src_many else
                "one_to_many" if tgt_many else "one_to_one")
    return len(exact_matches)/len(x), matched/total, total-matched, kind


def functional_dependency(rows, determinants, dependent):
    groups = defaultdict(Counter)
    for row in rows:
        key = tuple(row[index] for index in determinants)
        if all(value is not None for value in key) and row[dependent] is not None:
            groups[key][row[dependent]] += 1
    bad = [freq for freq in groups.values() if len(freq) > 1]
    return len(groups), len(bad), sum(freq.total() for freq in bad)


def entropy(freq):
    total = freq.total()
    if not total:
        return None
    val = -sum((n/total)*log2(n/total) for n in freq.values())
    return 0.0 if val == 0 else val


def priority(evidence, complexity, impact, risk):
    return round(.4*evidence + .2*complexity + .25*impact + .15*(1-risk), 3)


def showable(count, total, floor):
    return total >= floor and (count in (0, total) or min(count, total-count) >= floor)


def coverage(*regions):
    return ("partial" if any(r.coverage == "partial" for r in regions) else
            "sampled" if any(r.coverage == "sampled" for r in regions) else "exact")


def units(freq):
    return {value[:3] if value[0] in ("currency", "percent") else value[:1] for value in freq}


def compare_measures(result, regions):
    measures = {}
    for region in regions:
        for index, column in enumerate(region.columns):
            if column.role in MEASURE_ROLES:
                value = domain_concept(region.labels[index]) if index < len(region.labels) else None
                if value:
                    measures.setdefault(value, []).append((region, column))
    assessed = 0
    for group in measures.values():
        for (left, a), (right, b) in combinations(group, 2):
            if left.alias == right.alias:
                continue
            if assessed >= min(60, result.limits.relation_pairs):
                result.partial.add("semantic_pair_budget")
                return
            assessed += 1
            scope = f"{a.alias} → {b.alias}"
            if (a.role != b.role or left.role != right.role or conflict(a.vocabulary, b.vocabulary)
                    or left.role == "unclassified"):
                result.add("Semantics", scope, "semantic_match", "abstain", "candidate", None,
                           "different_type_grain_or_context")
                continue
            labels = jaccard(a.vocabulary, b.vocabulary)
            score = confidence({"header": 1, "type": 1, "uniqueness": None})
            result.add("Semantics", scope, "concept_match", round(score, 6), "candidate", None,
                       "declared_terminology_and_compatible_type; grain_owner_review")
            result.add("Semantics", scope, "name_jaccard", round(labels, 6), "candidate", None,
                       "lexical_overlap_separate_from_concept")


def discover_relationships(result):
    floor = result.limits.min_group
    eligible = [region for region in result.regions if region.resolved and len(region.sample) >= floor]
    pair_limit = result.limits.relation_pairs
    inventory = {}
    keys = {}
    assessed = omitted = conflicts = 0
    for region in eligible:
        population = len(region.sample)
        fields = []
        local_keys = []
        for index, column in enumerate(region.columns):
            values = [row[index] for row in region.sample]
            u, n, freq = uniqueness(values)
            state = coverage(region)
            if showable(n, population, floor) and n and showable(len(freq), n, floor):
                result.add("Relationships", column.alias, "uniqueness", round(u, 8), state, n)
            if n >= floor and freq and all(showable(count, n, floor) for count in freq.values()):
                result.add("Relationships", column.alias, "entropy_bits", round(entropy(freq), 8), state, n)
            if column.role not in KEY_TYPES:
                continue
            if n == population and len(freq) == population and len(units(freq)) == 1:
                local_keys.append(index)
                result.add("Relationships", column.alias, "single_key", 1, state, population,
                           "observed_not_business_key")
            if freq and len(units(freq)) == 1:
                fields.append((index, column, freq))
        if not local_keys:
            for left, right in combinations(fields[:8], 2):
                if assessed >= pair_limit:
                    omitted += 1
                    continue
                assessed += 1
                indexes = left[0], right[0]
                tuples = [tuple(row[i] for i in indexes) for row in region.sample]
                if all(None not in key for key in tuples) and len(set(tuples)) == population:
                    local_keys.append(indexes)
                    result.add("Relationships", region.alias, "composite_key",
                               f"C{indexes[0]+1:03}+C{indexes[1]+1:03}", coverage(region), population,
                               "minimal_within_single_and_two_column_search")
        keys[region.alias] = local_keys
        inventory[region.alias] = fields
        for first, column, freq in fields[:8]:
            if len(freq) <= 1 or len(freq) == population:
                continue
            for second, dep in enumerate(region.columns[:12]):
                if first == second or dep.role in ("unknown", "temporal", *MEASURE_ROLES):
                    continue
                if assessed >= pair_limit:
                    omitted += 1
                    continue
                assessed += 1
                groups, bad, rows = functional_dependency(region.sample, (first,), second)
                scope = f"{column.alias} → {dep.alias}"
                if groups < 2:
                    continue
                status = coverage(region)
                result.add("Relationships", scope, "fd_status", "satisfied" if not bad else "violations",
                           status, population, "complete_pairs_only")
                if showable(bad, groups, floor):
                    result.add("Relationships", scope, "fd_violation_groups", bad, status, groups)
                if showable(rows, population, floor):
                    result.add("Relationships", scope, "fd_violation_rows", rows, status, population)
                if (not bad and status == "exact" and not region.formula_count and
                    all(row[first] is not None and row[second] is not None for row in region.sample)):
                    result.proposals.append({
                        "op": "decompose", "regions": [region.alias],
                        "columns": [f"C{first+1:03}", f"C{second+1:03}"],
                        "evidence": "fd_observed_check_join_again", "approved": False,
                    })
                    result.add("TO-BE", region.alias, "dimension_projection", scope, "candidate",
                               population, "verify_join_bag_and_business_grain")
    for left, right in combinations(eligible, 2):
        for (li, a, x) in inventory[left.alias]:
            for (ri, b, y) in inventory[right.alias]:
                if assessed >= pair_limit:
                    omitted += 1
                    continue
                similarity = jaccard(a.vocabulary, b.vocabulary)
                if not similarity or similarity < .34:
                    continue
                assessed += 1
                if conflict(a.vocabulary, b.vocabulary) or units(x) != units(y):
                    conflicts += 1
                    continue
                for source, target, xfreq, yfreq in ((a, b, x, y), (b, a, y, x)):
                    ratio, row_coverage, unmatched, multiplicity = inclusion(xfreq, yfreq)
                    if ratio is None:
                        continue
                    state = coverage(left, right)
                    label = f"{source.alias} → {target.alias}"
                    if showable(unmatched, xfreq.total(), floor) and showable(
                        len(set(xfreq) - set(yfreq)), len(xfreq), floor
                    ):
                        result.add("Relationships", label, "inclusion", round(ratio, 8), state, len(xfreq),
                                   "distinct_typed_values")
                        result.add("Relationships", label, "row_coverage", round(row_coverage, 8), state,
                                   xfreq.total(), "nonblank_rows")
                        result.add("Relationships", label, "unmatched", unmatched, state, xfreq.total())
                    result.add("Relationships", label, "multiplicity", multiplicity, state, None,
                               "observed_matching_values")
                    result.add("Relationships", label, "name_jaccard", round(similarity, 8), "candidate", None,
                               "title_evidence_only")
                    target_region = right if target is b else left
                    target_index = ri if target is b else li
                    if (state == "exact" and unmatched == 0 and ratio == 1 and target_index in keys[target_region.alias]
                        and xfreq.total() == (left.rows if source is a else right.rows)
                        and len(xfreq) >= min(3, floor)):
                        result.joins.append((source.alias, target.alias))
                        result.add("TO-BE", label, "possible_fk", multiplicity, "candidate",
                                   xfreq.total(), "confirm_grain_and_business_key")
    for region in eligible:
        if region.coverage == "exact" and not region.formula_count and region.columns:
            first = next((key for key in keys[region.alias] if isinstance(key, int)), None)
            if first is not None and first != 0:
                columns = [f"C{first+1:03}", *(f"C{i+1:03}" for i in range(region.width) if i != first)]
                result.proposals.append({"op": "reorder", "regions": [region.alias], "columns": columns,
                                         "evidence": "observed_single_column_key", "approved": False})
            result.proposals.append({"op": "rename", "regions": [region.alias], "columns": [],
                                     "evidence": "alias_named_model_table", "approved": False})
        result.add("TO-BE", region.alias, "source_mapping", region.alias, "candidate", region.rows,
                   "preserve_row_grain_and_duplicates")
    for left, right in combinations(eligible, 2):
        if (coverage(left, right) == "exact" and left.role == right.role and
                left.role in ("fact", "dimension", "reference", "mapping") and
                left.labels == right.labels and not (left.formula_count or right.formula_count) and
                len(left.columns) == len(right.columns) == left.width and
                all(a.role == b.role and a.role != "unknown" and
                    set(a.kinds) == set(b.kinds) and len(a.kinds) == 1
                    for a, b in zip(left.columns, right.columns, strict=True))):
            result.proposals.append({"op": "append", "regions": [left.alias, right.alias], "columns": [],
                                     "evidence": "matching_typed_schema_confirm_grain", "approved": False})
    if len(result.proposals) > 180:
        del result.proposals[180:]
        result.partial.add("plan_operation_budget")
    tier = {"decompose": (0, "substantive_normalization"), "append": (1, "substantive_consolidation"),
            "reorder": (2, "cosmetic_column_order"), "rename": (3, "cosmetic_table_naming")}
    result.proposals.sort(key=lambda op: (tier.get(op["op"], (9, ""))[0], tuple(op["regions"]), tuple(op["columns"])))
    for number, operation in enumerate(result.proposals, 1):
        rank_label = tier.get(operation["op"], (9, "other"))[1]
        result.add("TO-BE", " → ".join(operation["regions"]), f"P{number:03} {operation['op']}",
                   " ".join(operation["columns"]) or None, "candidate", None, f"{operation['evidence']}; {rank_label}")
    compare_measures(result, eligible)
    result.add("Relationships", "Workbook", "evaluated_candidate_checks", assessed, "exact", assessed)
    result.add("Relationships", "Workbook", "comparison_budget_or_skips", omitted, "exact", omitted)
    result.add("Relationships", "Workbook", "conflicting_units_or_terms", conflicts, "exact", conflicts)
    if omitted:
        result.partial.add("relationship_pair_budget")
    for n, (source, target) in enumerate(result.joins[:80], 1):
        result.add("Findings", f"{source} → {target}", f"A{n:03} possible_key_relationship",
                   priority(1, .5, .6, .4), "candidate", None,
                   "substantive_architecture; typed_inclusion; confirm owner and grain; no automatic FK")
