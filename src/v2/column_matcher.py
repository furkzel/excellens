"""Explainable, bilingual (EN/TR) Unicode-aware schema column matching with ambiguity conflict guards."""
import re
from typing import Any
import unicodedata

from src.v2.partner_contracts import CanonicalColumnSpec, PartnerContract

_TR_PRE_MAP = str.maketrans({
    "İ": "i",
    "I": "i",
    "ı": "i",
    "Ş": "s",
    "ş": "s",
    "Ğ": "g",
    "ğ": "g",
    "Ü": "u",
    "ü": "u",
    "Ö": "o",
    "ö": "o",
    "Ç": "c",
    "ç": "c",
})

# Bilingual EN/TR canonical business token map for actuarial/insurance domain matching
_BILINGUAL_MAP: dict[str, str] = {
    "brut": "gross",
    "gross": "gross",
    "net": "net",
    "yazilan": "written",
    "uretim": "written",
    "written": "written",
    "kazanilan": "earned",
    "tahakkuk": "earned",
    "earned": "earned",
    "prim": "premium",
    "primi": "premium",
    "premium": "premium",
    "police": "policy",
    "policy": "policy",
    "pol": "policy",
    "musteri": "customer",
    "customer": "customer",
    "client": "customer",
    "sigortali": "customer",
    "hasar": "claim",
    "claim": "claim",
    "claims": "claim",
    "odeme": "paid",
    "odenen": "paid",
    "paid": "paid",
    "duzenleme": "issue",
    "tanzim": "issue",
    "issue": "issue",
    "baslangic": "effective",
    "yururluk": "effective",
    "effective": "effective",
    "eff": "effective",
    "islem": "transaction",
    "transaction": "transaction",
    "txn": "transaction",
    "donem": "period",
    "period": "period",
    "reporting": "reporting",
    "rapor": "reporting",
    "tarih": "date",
    "tarihi": "date",
    "date": "date",
    "dt": "date",
    "no": "id",
    "numara": "id",
    "numarasi": "id",
    "kimlik": "id",
    "id": "id",
    "kod": "code",
    "kodu": "code",
    "code": "code",
    "tutar": "amount",
    "tutari": "amount",
    "amount": "amount",
    "amt": "amount",
    "oran": "rate",
    "orani": "rate",
    "yuzde": "percent",
    "rate": "rate",
    "pct": "percent",
    "percent": "percent",
    "ratio": "rate",
    "para": "currency",
    "doviz": "currency",
    "currency": "currency",
    "ccy": "currency",
    "urun": "product",
    "product": "product",
    "brans": "lob",
    "lob": "lob",
    "acentelik": "partner",
    "acente": "partner",
    "broker": "partner",
    "partner": "partner",
    "durum": "status",
    "status": "status",
    "bolge": "region",
    "region": "region",
    "il": "city",
    "sehir": "city",
}

# Conflicting financial/temporal/identifier concepts that MUST block silent auto-mapping
CONFLICT_PAIRS: tuple[tuple[str, str, str], ...] = (
    ("gross", "net", "gross_vs_net_concept_conflict"),
    ("written", "earned", "written_vs_earned_concept_conflict"),
    ("issue", "effective", "issue_vs_effective_date_conflict"),
    ("issue", "transaction", "issue_vs_transaction_date_conflict"),
    ("effective", "transaction", "effective_vs_transaction_date_conflict"),
    ("transaction", "period", "transaction_date_vs_reporting_period_conflict"),
    ("customer", "policy", "customer_id_vs_policy_id_conflict"),
    ("policy", "claim", "policy_id_vs_claim_id_conflict"),
    ("customer", "claim", "customer_id_vs_claim_id_conflict"),
    ("amount", "percent", "amount_vs_percentage_conflict"),
    ("amount", "rate", "amount_vs_rate_conflict"),
)

_CURRENCY_TOKENS = frozenset({"eur", "usd", "try", "tl", "gbp", "chf"})
_UNIT_TOKENS = {
    "thousands": frozenset({"k", "000", "bin", "thousand", "thousands", "milyon", "mn"}),
    "millions": frozenset({"m", "mn", "mio", "million", "millions", "milyon"}),
}


def normalize_column_text(text: str) -> str:
    """Turkish and Unicode-aware lowercased alphanumeric normalization."""
    if not text:
        return ""
    mapped = text.translate(_TR_PRE_MAP)
    # Split camelCase before lowering
    mapped = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", mapped)
    decomposed = unicodedata.normalize("NFKD", mapped)
    ascii_ish = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    cleaned = re.sub(r"[^a-zA-Z0-9]+", " ", ascii_ish).strip().lower()
    return cleaned


def tokenize_canonical(text: str) -> tuple[str, ...]:
    """Return normalized bilingual token sequence for a header or alias."""
    norm = normalize_column_text(text)
    if not norm:
        return ()
    return tuple(_BILINGUAL_MAP.get(tok, tok) for tok in norm.split())


def _dice_similarity(a: str, b: str) -> float:
    a_c = a.replace(" ", "")
    b_c = b.replace(" ", "")
    if not a_c or not b_c:
        return 0.0
    if a_c == b_c:
        return 1.0
    if len(a_c) < 2 or len(b_c) < 2:
        return 1.0 if a_c == b_c else 0.0
    bg_a = {a_c[i : i + 2] for i in range(len(a_c) - 1)}
    bg_b = {b_c[i : i + 2] for i in range(len(b_c) - 1)}
    return (2.0 * len(bg_a & bg_b)) / (len(bg_a) + len(bg_b))


def _levenshtein_ratio(a: str, b: str) -> float:
    sa = a.replace(" ", "")
    sb = b.replace(" ", "")
    if sa == sb:
        return 1.0
    la, lb = len(sa), len(sb)
    if not la or not lb:
        return 0.0
    prev = list(range(lb + 1))
    for i, ca in enumerate(sa, 1):
        cur = [i]
        for j, cb in enumerate(sb, 1):
            cost = 0 if ca == cb else 1
            cur.append(min(cur[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = cur
    return 1.0 - (prev[lb] / max(la, lb))


def _type_compatible(col_facts: Any, spec: CanonicalColumnSpec) -> tuple[bool, float, str]:
    if col_facts is None:
        return True, 0.5, "no_col_profile"
    role = getattr(col_facts, "role", "unknown")
    kinds = dict(getattr(col_facts, "kinds", {}) or {})
    et = spec.expected_type
    if et == "identifier":
        if role == "identifier" or ("text" in kinds and "number" not in kinds):
            return True, 1.0, "identifier_or_text_compatible"
        if kinds and all(k == "number" for k in kinds):
            return True, 0.65, "numeric_id_possible_check_leading_zeros"
        return True, 0.5, "weak_identifier_type"
    if et == "text":
        if "text" in kinds or role in ("text", "dimension", "unknown"):
            return True, 1.0, "text_compatible"
        return False, 0.0, f"incompatible_types:{list(kinds)}"
    if et in ("currency", "number"):
        if et == "currency" and role == "percentage_rate":
            return False, 0.0, "currency_vs_percentage_type_conflict"
        if any(k in kinds for k in ("number", "currency")):
            return True, 1.0, "numeric_currency_compatible"
        if role in ("numeric_measure", "currency_amount"):
            return True, 1.0, "numeric_role_compatible"
        if not kinds:
            return True, 0.5, "empty_column_unknown_type"
        return False, 0.0, f"incompatible_non_numeric:{list(kinds)}"
    if et == "percent":
        if role == "currency_amount" or "currency" in kinds:
            return False, 0.0, "percentage_vs_currency_type_conflict"
        if "percent" in kinds or role == "percentage_rate":
            return True, 1.0, "percent_compatible"
        if "number" in kinds:
            return True, 0.6, "plain_decimal_could_be_rate"
        return False, 0.0, f"incompatible_percent:{list(kinds)}"
    if et == "date":
        if "date" in kinds or "date_serial" in kinds or role == "temporal":
            return True, 1.0, "temporal_compatible"
        if "text" in kinds:
            return True, 0.6, "date_text_string_candidate"
        if not kinds:
            return True, 0.5, "empty_date_column"
        return False, 0.0, f"incompatible_date:{list(kinds)}"
    if et == "boolean":
        if "boolean" in kinds or role == "boolean":
            return True, 1.0, "boolean_compatible"
        if "text" in kinds or "number" in kinds:
            return True, 0.6, "boolean_encoded_candidate"
        return False, 0.0, "incompatible_boolean"
    return True, 0.5, "fallback"


def _detect_concept_conflicts(src_tokens: frozenset[str], spec: CanonicalColumnSpec) -> list[str]:
    tgt_tokens = set(tokenize_canonical(spec.canonical_name))
    if spec.concept_tag:
        tgt_tokens.update(tokenize_canonical(spec.concept_tag))
    conflicts: list[str] = []
    for t1, t2, label in CONFLICT_PAIRS:
        if (t1 in src_tokens and t2 in tgt_tokens) or (t2 in src_tokens and t1 in tgt_tokens):
            conflicts.append(label)
    # Currency code mismatch in header vs contract column currency
    src_ccys = src_tokens & _CURRENCY_TOKENS
    if spec.currency and src_ccys and spec.currency.lower() not in src_ccys:
        conflicts.append(f"currency_mismatch:{','.join(sorted(src_ccys))}!={spec.currency}")
    # Unit-scale mismatch
    if spec.unit_scale == "units":
        if src_tokens & _UNIT_TOKENS["thousands"]:
            conflicts.append("unit_scale_mismatch:thousands_vs_units")
        elif src_tokens & _UNIT_TOKENS["millions"]:
            conflicts.append("unit_scale_mismatch:millions_vs_units")
    elif spec.unit_scale == "thousands" and src_tokens & _UNIT_TOKENS["millions"]:
        conflicts.append("unit_scale_mismatch:millions_vs_thousands")
    return conflicts


def _value_pattern_score(region: Any, col_idx: int, spec: CanonicalColumnSpec) -> float:
    """Inspect bounded sample rows inside region for value-pattern compatibility (no raw value leak)."""
    if not getattr(region, "sample", ()):
        return 0.5
    if spec.value_pattern:
        try:
            rx = re.compile(spec.value_pattern)
        except re.error:
            return 0.5
        hits = 0
        total = 0
        for row in region.sample[:64]:
            if col_idx >= len(row):
                continue
            cell = row[col_idx]
            if cell is None:
                continue
            raw_v = cell[-1]
            if raw_v is None:
                continue
            total += 1
            if rx.match(str(raw_v)):
                hits += 1
        return (hits / total) if total else 0.5
    if spec.expected_type == "identifier":
        # Prefer strings or digit-IDs rather than decimal floats with fractions
        text_or_int = 0
        total = 0
        for row in region.sample[:64]:
            if col_idx >= len(row):
                continue
            cell = row[col_idx]
            if cell is None:
                continue
            total += 1
            kind = cell[0]
            if kind == "text" or (kind == "number" and "." not in str(cell[-1])):
                text_or_int += 1
        return (text_or_int / total) if total else 0.5
    return 0.7


def match_columns_to_contract(
    region: Any,
    contract: PartnerContract,
    *,
    result: Any = None,
    report_policy: str = "redacted",
) -> dict[str, Any]:
    """Explainably match a region's columns against a PartnerContract without fuzzy-only blind merges."""
    show_names = report_policy == "internal"
    labels = tuple(getattr(region, "labels", ()) or ())
    col_facts_list = tuple(getattr(region, "columns", ()) or ())

    column_results: list[dict[str, Any]] = []
    used_canon_scores: dict[str, list[tuple[int, float]]] = {}

    for idx in range(region.width):
        c_id = f"C{idx + 1:03}"
        raw_lbl = labels[idx] if idx < len(labels) else c_id
        cf = col_facts_list[idx] if idx < len(col_facts_list) else None
        norm_src = normalize_column_text(raw_lbl)
        src_toks_seq = tokenize_canonical(raw_lbl)
        src_toks = frozenset(src_toks_seq)

        # Neighboring column tokens give context (e.g., Currency adjacent to Amount)
        nb_toks: set[str] = set()
        if idx > 0 and idx - 1 < len(labels):
            nb_toks.update(tokenize_canonical(labels[idx - 1]))
        if idx + 1 < len(labels):
            nb_toks.update(tokenize_canonical(labels[idx + 1]))

        candidates: list[dict[str, Any]] = []
        for spec in contract.columns:
            all_names = (spec.canonical_name, *spec.aliases)
            exact_hit = any(normalize_column_text(nm) == norm_src and norm_src != "" for nm in all_names)
            best_str_sim = max(
                (_dice_similarity(norm_src, normalize_column_text(nm)) * 0.5
                 + _levenshtein_ratio(norm_src, normalize_column_text(nm)) * 0.5)
                for nm in all_names
            ) if norm_src else 0.0

            best_tok_jac = 0.0
            for nm in all_names:
                nt = set(tokenize_canonical(nm))
                if src_toks or nt:
                    jac = len(src_toks & nt) / max(1, len(src_toks | nt))
                    if jac > best_tok_jac:
                        best_tok_jac = jac

            compat, type_sc, type_reason = _type_compatible(cf, spec)
            val_sc = _value_pattern_score(region, idx, spec)
            conflicts = _detect_concept_conflicts(src_toks, spec)

            nb_bonus = 0.05 if (spec.currency and nb_toks & {"currency", "ccy", spec.currency.lower()}) else 0.0
            score = (
                0.35 * (1.0 if exact_hit else best_str_sim)
                + 0.25 * best_tok_jac
                + 0.25 * type_sc
                + 0.15 * val_sc
                + nb_bonus
            )
            score = min(1.0, score)

            evidence = [type_reason]
            if exact_hit:
                evidence.append("exact_normalized_name_or_alias")
            else:
                evidence.append(f"name_sim={best_str_sim:.2f},tok_jaccard={best_tok_jac:.2f},val_pat={val_sc:.2f}")
            if nb_bonus > 0:
                evidence.append("neighboring_currency_context")

            candidates.append({
                "canonical_name": spec.canonical_name,
                "score": round(score, 4),
                "exact_hit": exact_hit,
                "type_compatible": compat,
                "conflicts": conflicts,
                "evidence": evidence,
            })

        candidates.sort(key=lambda c: (-int(c["exact_hit"] and not c["conflicts"] and c["type_compatible"]), -c["score"]))
        best = candidates[0] if candidates else None
        second = candidates[1] if len(candidates) > 1 else None

        state = "unmatched"
        chosen_canon: str | None = None
        if best is not None:
            margin = best["score"] - (second["score"] if second else 0.0)
            if best["conflicts"] or not best["type_compatible"]:
                if best["score"] >= 0.40 or best["conflicts"]:
                    state = "ambiguous"
                    chosen_canon = best["canonical_name"]
            elif best["exact_hit"] and (second is None or not second["exact_hit"] or margin >= 0.10):
                state = "verified_exact"
                chosen_canon = best["canonical_name"]
            elif best["score"] >= 0.62:
                if second is not None and second["type_compatible"] and not second["conflicts"] and margin < 0.08:
                    state = "ambiguous"
                    chosen_canon = best["canonical_name"]
                else:
                    state = "inferred_suggestion"
                    chosen_canon = best["canonical_name"]
            elif best["score"] >= 0.45:
                state = "ambiguous"
                chosen_canon = best["canonical_name"]

        if chosen_canon and state in ("verified_exact", "inferred_suggestion"):
            used_canon_scores.setdefault(chosen_canon, []).append((idx, best["score"] if best else 0.0))

        column_results.append({
            "source_col_id": c_id,
            "source_alias": f"{region.alias}/{c_id}",
            "source_header": raw_lbl if show_names else c_id,
            "canonical_name": chosen_canon if state != "unmatched" else None,
            "mapping_state": state,
            "heuristic_score": best["score"] if best else 0.0,
            "is_calibrated_probability": False,
            "requires_user_approval": state != "verified_exact" or not contract.approved,
            "conflicts": list(best["conflicts"]) if best else [],
            "evidence": list(best["evidence"]) if best else [],
            "runner_up": (
                {"canonical_name": second["canonical_name"], "score": second["score"]}
                if second and second["score"] >= 0.45 else None
            ),
        })

    # If multiple source columns mapped to the same canonical contract column, mark lower-confidence or tied ones ambiguous
    for canon, hits in used_canon_scores.items():
        if len(hits) > 1:
            for col_r in column_results:
                if col_r["canonical_name"] == canon:
                    col_r["mapping_state"] = "ambiguous"
                    col_r["requires_user_approval"] = True
                    col_r["conflicts"].append(f"duplicate_target_mapping:{canon}")

    matched_canons = {r["canonical_name"] for r in column_results if r["mapping_state"] in ("verified_exact", "inferred_suggestion")}
    missing_required = [c.canonical_name for c in contract.columns if c.required and c.canonical_name not in matched_canons]
    unmatched_source = [r["source_col_id"] for r in column_results if r["mapping_state"] == "unmatched"]
    ambiguous_cols = [r["source_col_id"] for r in column_results if r["mapping_state"] == "ambiguous"]

    return {
        "region": region.alias,
        "contract_id": contract.contract_id,
        "contract_version": contract.contract_version,
        "columns": column_results,
        "missing_required_columns": missing_required,
        "unmatched_source_columns": unmatched_source,
        "ambiguous_columns": ambiguous_cols,
        "all_required_present": not missing_required,
    }
