"""Headless GUI workflow controllers for manual region overrides, bounded preview, and Plan v2 approval."""
from contextlib import ExitStack
import json
from pathlib import Path
from typing import Any

from src.capabilities import CapabilityState
from src.extractor import WorkbookReader
from src.models import AnalysisResult, Limits, Policy
from src.security import AuditError, Package, local_path
from src.v2.ingest import IngestionCounters, resolve_batch_shared_strings, scan_worksheet_single_pass
from src.v2.regions import OVERRIDE_SCHEMA, read_region_overrides


def build_region_override_document(
    source_sha256: str | None,
    overrides: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "schema": OVERRIDE_SCHEMA,
        "source_sha256": source_sha256,
        "overrides": list(overrides),
    }


def save_region_overrides(
    path: Path,
    source_sha256: str | None,
    overrides: list[dict[str, Any]],
) -> Path:
    """Validate and save manual region overrides JSON locally."""
    local_path(path)
    doc = build_region_override_document(source_sha256, overrides)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # Self-validate with strict parser; remove invalid output if check fails
    try:
        read_region_overrides(path)
    except Exception:
        if path.exists():
            path.unlink()
        raise
    return path


def bounded_region_preview(
    source_path: Path,
    region_spec: Any,
    *,
    allow_preview: bool = False,
    allow_visible_shared_strings: bool = False,
    max_rows: int = 25,
) -> dict[str, Any]:
    """Read-only, authorization-gated bounded preview (max 50 rows) never exposing restricted scope."""
    if not allow_preview:
        raise AuditError("preview_permission", 2, ("explicit_preview_consent_required",))
    if not getattr(region_spec, "resolved", False) or "hidden_intersection" in getattr(region_spec, "flags", ()):
        raise AuditError("restricted_override", 4, ("region_restricted_or_unresolved",))

    local_path(source_path)
    capped_rows = max(1, min(50, int(max_rows)))
    limits = Limits()
    policy = Policy("profile", allow_visible_shared_strings=allow_visible_shared_strings, engine="v2")
    res = AnalysisResult("profile", limits)

    with ExitStack() as stack:
        stream = stack.enter_context(source_path.open("rb"))
        package = stack.enter_context(Package(stream, limits))
        reader = WorkbookReader(package, policy, res, stack)
        reader.load_metadata()
        sheet = next((s for s in reader.sheets if s.alias == region_spec.sheet), None)
        if sheet is None or not reader.accessible(sheet):
            raise AuditError("restricted_override", 4, (region_spec.sheet,))

        has_sst = bool(reader.linked("sharedStrings", "shared_strings"))
        restricted_pool = any(
            s.protected or s.visibility != "visible" or s.kind not in ("worksheet", "chartsheet")
            or s.hidden_rows or s.hidden_columns
            for s in reader.sheets
        )
        if has_sst and restricted_pool and not allow_visible_shared_strings:
            return {
                "region": region_spec.alias,
                "headers": list(region_spec.labels),
                "rows": [],
                "status": CapabilityState.RESTRICTED.value,
                "reason": "shared_strings_restricted",
            }
        if has_sst and not restricted_pool:
            reader.load_strings()

        counters = IngestionCounters()
        out = scan_worksheet_single_pass(
            package, sheet, policy, res, counters, reader.styles, reader.formats,
            reader.date1904, chunk_rows=4096, collect_batches=True,
            strings=reader.strings if (has_sst and not restricted_pool) else None,
        )
        if out.protected_aborted or any(region_spec.header <= hr <= region_spec.last for hr in out.restricted_rows):
            raise AuditError("restricted_override", 4, ("hidden_row_or_protection",))
        if any(region_spec.left <= hi and region_spec.right >= lo for lo, hi in sheet.hidden_columns):
            raise AuditError("restricted_override", 4, ("hidden_column",))

        if has_sst and restricted_pool and allow_visible_shared_strings:
            from src.extractor import Strings, rich_text
            sst_parts = reader.linked("sharedStrings", "shared_strings")
            if sst_parts:
                reader.strings = Strings(limits, None, stack, res, scoped=True)
                needed = out.sst_indices_needed
                si_counter = -1
                accepted: list[int] = []

                def allow_si(_attrs):
                    nonlocal si_counter
                    si_counter += 1
                    if si_counter in needed:
                        accepted.append(si_counter)
                        return True
                    return False

                pos = 0
                for path, e in reader.spreadsheet(sst_parts[0], "sst", retain=("si",), conditional={"si": allow_si}):
                    idx = accepted[pos]
                    pos += 1
                    reader.strings.add_at(idx, rich_text(e, path[-1][1:].split("}", 1)[0]))
                    if not reader.strings.available:
                        break
                reader.strings.finish()
                resolve_batch_shared_strings(out.batches, reader.strings, counters)

        preview_rows: list[list[Any]] = []
        excluded = getattr(region_spec, "excluded_rows", ())
        for b in out.batches:
            for idx_in_b, row_num in enumerate(b.row_numbers):
                if row_num < region_spec.first or row_num > region_spec.last or (excluded and row_num in excluded):
                    continue
                s_i, e_i = b.row_slices[idx_in_b]
                by_col = {b.cols[i]: i for i in range(s_i, e_i)}
                row_vals = []
                for col_i in range(region_spec.left, region_spec.right + 1):
                    c_pos = by_col.get(col_i)
                    if c_pos is None or b.kinds[c_pos] == "blank":
                        row_vals.append(None)
                    elif b.kinds[c_pos] == "text":
                        row_vals.append(b.values[c_pos])
                    else:
                        row_vals.append(b.raw_values[c_pos] if b.raw_values[c_pos] is not None else str(b.values[c_pos]))
                preview_rows.append(row_vals)
                if len(preview_rows) >= capped_rows:
                    break
            if len(preview_rows) >= capped_rows:
                break

        return {
            "region": region_spec.alias,
            "headers": list(region_spec.labels),
            "rows": preview_rows,
            "status": CapabilityState.VERIFIED.value,
            "truncated": region_spec.rows > len(preview_rows),
        }


def save_approved_plan_any(
    source_plan_path: Path,
    target_plan_path: Path,
    approved_ids: list[str] | list[int],
    lossy_approved_ids: set[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    """Approve selected non-conflicting steps in either schema=2 (steps) or schema=1 (operations)."""
    local_path(source_plan_path)
    local_path(target_plan_path)
    data = json.loads(source_plan_path.read_text(encoding="utf-8"))
    schema_ver = data.get("schema", 1)
    if schema_ver == 2:
        chosen = {str(x) for x in approved_ids}
        lossy_ok = set(lossy_approved_ids)
        if not chosen:
            raise AuditError("plan_approval", 2)
        for step in data.get("steps", ()):
            sid = str(step.get("step_id", ""))
            active = sid in chosen
            step["approved"] = active
            if active and step.get("lossy"):
                if sid not in lossy_ok:
                    raise AuditError("plan_approval", 2)
                step["lossy_approved"] = True
        data["approved"] = True
        target_plan_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return data

    # Fallback to schema v1 integer indices
    from src.gui import save_approved_plan
    return save_approved_plan(source_plan_path, target_plan_path, [int(i) for i in approved_ids])


def extract_advisor_view_data(result: Any) -> dict[str, list[tuple]]:
    """Convert AnalysisResult R02 fields into privacy-safe tuples for Tkinter Treeviews."""
    if result is None:
        return {"sheets_regions": [], "relationships": [], "model_steps": []}

    s_cls = getattr(result, "sheet_classifications", {}) or {}
    r_cls = getattr(result, "region_classifications", {}) or {}
    show_names = getattr(result, "report_policy", "redacted") == "internal"

    sheets_regions: list[tuple] = []
    for s_alias, cls_obj in sorted(s_cls.items()):
        s_name = result.aliases.get(s_alias, s_alias) if show_names else s_alias
        roles_str = ", ".join(f"{r.role} ({r.heuristic_score:.2f})" for r in cls_obj.roles[:2])
        sheets_regions.append((s_alias, "sheet", s_name, "—", roles_str, "restricted" if cls_obj.restricted else "parsed"))
    for reg in getattr(result, "regions", ()):
        rc = r_cls.get(reg.alias)
        r_name = result.aliases.get(reg.alias, reg.alias) if show_names else reg.alias
        rng = f"R{reg.header}-R{reg.last} C{reg.left}-C{reg.right}"
        roles_str = rc.primary_role if rc is not None else reg.role
        st = "resolved" if reg.resolved else ",".join(sorted(reg.flags))
        sheets_regions.append((reg.alias, f"region:{reg.kind}", f"{r_name} [{rng}]", reg.rows, roles_str, st))

    relationships: list[tuple] = []
    rel_rep = getattr(result, "relational_report", None) or {}
    for k in rel_rep.get("keys", ()):
        if k.get("is_unique_key") or k.get("duplicate_rows", 0) > 0:
            lbl = f"{k['region']}/{k['columns'][0]}"
            status = "UNIQUE KEY" if k.get("is_unique_key") else f"non-unique (dups={k.get('duplicate_rows')})"
            relationships.append((lbl, "PK check", status, f"rows={k.get('row_count')}", k.get("capability")))
    for ck in rel_rep.get("composite_keys", ()):
        if ck.get("is_unique_key"):
            lbl = f"{ck['region']} ({'+'.join(ck['columns'])})"
            relationships.append((lbl, "Composite PK", "UNIQUE KEY", f"rows={ck.get('row_count')}", ck.get("capability")))
    for fk in rel_rep.get("foreign_keys", ()):
        lbl = f"{fk['source_region']}.{fk['source_columns'][0]} -> {fk['target_region']}.{fk['target_columns'][0]}"
        status = "VALID FK CANDIDATE" if fk.get("valid_fk_candidate") else f"REJECTED (orphans={fk.get('orphan_rows')})"
        relationships.append((lbl, "FK check", status, f"mult={fk.get('multiplicity')}", fk.get("capability")))
    for cfk in rel_rep.get("composite_foreign_keys", ()):
        lbl = f"{cfk['source_region']}{cfk['source_columns']} -> {cfk['target_region']}{cfk['target_columns']}"
        status = "VALID COMPOSITE FK" if cfk.get("valid_fk_candidate") else f"REJECTED (orphans={cfk.get('orphan_rows')})"
        relationships.append((lbl, "Composite FK", status, f"mult={cfk.get('multiplicity')}", cfk.get("capability")))
    if not relationships:
        for s_a, t_a in getattr(result, "joins", ()):
            relationships.append((f"{s_a} -> {t_a}", "FK candidate", "observed", "sampled/exact", "inferred"))

    model_steps: list[tuple] = []
    advice = getattr(result, "schema_advice", None)
    if advice is not None:
        draft = getattr(advice, "plan_v2_draft", {}) or {}
        for step in draft.get("steps", ()):
            model_steps.append((
                step.get("step_id", ""),
                step.get("op", ""),
                ", ".join(step.get("regions", ())),
                step.get("output_name", ""),
                "yes" if step.get("approved") else "pending_approval",
            ))

    return {
        "sheets_regions": sheets_regions,
        "relationships": relationships,
        "model_steps": model_steps,
    }
