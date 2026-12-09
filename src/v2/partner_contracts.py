"""Versioned Partner Schema Contracts (schema=1) and fresh workbook-bound Plan v2 generators."""
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any

from src.exporter import json_file, safe_sql_name, strict_json
from src.security import AuditError, local_path
from src.version import MAPPING_SCHEMA_VERSION

PARTNER_CONTRACT_SCHEMA = 1
ALLOWED_CONTRACT_TYPES = frozenset({
    "text", "number", "currency", "percent", "date", "boolean", "identifier",
})
ALLOWED_MISSING_POLICIES = frozenset({"forbid", "allow", "flag"})
ALLOWED_PERIOD_POLICIES = frozenset({"monthly", "quarterly", "annual", "ad_hoc"})


@dataclass(frozen=True, slots=True)
class CanonicalColumnSpec:
    """Versioned canonical column definition inside a partner schema contract."""

    canonical_name: str
    aliases: tuple[str, ...] = ()
    required: bool = True
    expected_type: str = "text"
    is_key: bool = False
    allowed_values: tuple[str, ...] = ()
    missing_policy: str = "flag"
    currency: str | None = None
    unit_scale: str = "units"
    concept_tag: str = ""
    value_pattern: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "canonical_name": self.canonical_name,
            "aliases": list(self.aliases),
            "required": self.required,
            "expected_type": self.expected_type,
            "is_key": self.is_key,
            "allowed_values": list(self.allowed_values),
            "missing_policy": self.missing_policy,
            "currency": self.currency,
            "unit_scale": self.unit_scale,
            "concept_tag": self.concept_tag,
            "value_pattern": self.value_pattern,
        }


@dataclass(frozen=True, slots=True)
class PartnerContract:
    """Reusable, versioned partner schema & quality contract (never auto-overwritten on drift)."""

    contract_id: str
    partner_id: str
    contract_version: int = 1
    schema_version: int = PARTNER_CONTRACT_SCHEMA
    approved: bool = False
    business_grain: str = "one_row_per_record"
    reporting_period_policy: str = "monthly"
    currency: str | None = None
    unit_scale: str = "units"
    expected_structure: dict[str, Any] = field(default_factory=dict)
    columns: tuple[CanonicalColumnSpec, ...] = ()
    approved_transformations: tuple[dict[str, Any], ...] = ()
    quality_rules: dict[str, Any] = field(default_factory=dict)
    version_history: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "contract_id": self.contract_id,
            "partner_id": self.partner_id,
            "contract_version": self.contract_version,
            "approved": self.approved,
            "business_grain": self.business_grain,
            "reporting_period_policy": self.reporting_period_policy,
            "currency": self.currency,
            "unit_scale": self.unit_scale,
            "expected_structure": dict(self.expected_structure),
            "columns": [c.to_dict() for c in self.columns],
            "approved_transformations": [dict(t) for t in self.approved_transformations],
            "quality_rules": dict(self.quality_rules),
            "version_history": [dict(v) for v in self.version_history],
        }


def canonical_json_sha256(obj: Any) -> str:
    """Compute SHA-256 over compact sorted UTF-8 canonical JSON (portable across OS line endings)."""
    payload = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def file_sha256(path: Path) -> str:
    """Compute streaming SHA-256 hex digest of an actual local file on disk."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            h.update(chunk)
    return h.hexdigest()


def contract_sha256(contract: PartnerContract) -> str:
    """Deterministic SHA-256 over canonical JSON representation of a PartnerContract."""
    return canonical_json_sha256(contract.to_dict())


def _mapping_hash_payload(mapping: dict[str, Any]) -> dict[str, Any]:
    return {
        "contract_id": mapping.get("contract_id"),
        "contract_version": mapping.get("contract_version"),
        "contract_sha256": mapping.get("contract_sha256"),
        "source_sha256": mapping.get("source_sha256"),
        "approved_regions": list(mapping.get("approved_regions") or sorted((mapping.get("region_mappings") or {}).keys())),
        "authorization_scope": mapping.get("authorization_scope") or {},
        "region_mappings": mapping.get("region_mappings") or {},
        "value_mappings": mapping.get("value_mappings") or {},
    }


def build_approved_mapping_snapshot(
    raw_mapping: dict[str, Any],
    *,
    contract: PartnerContract,
    source_sha256: str,
    authorization_scope: dict[str, Any],
    execution_run_id: str,
    approved_by: str = "owner",
    approved_utc: str | None = None,
    promote_inferred: bool = True,
) -> dict[str, Any]:
    """Bind an approved column mapping to exact contract, source SHA-256, region scope, and canonical digest."""
    if not contract.approved:
        raise AuditError("plan_approval", 2, ("unapproved_partner_contract",))
    if not isinstance(raw_mapping, dict):
        raise AuditError("invalid_plan_mapping", 2)

    raw_regions = raw_mapping.get("region_mappings") or {}
    if not isinstance(raw_regions, dict) or not raw_regions:
        raise AuditError("invalid_plan_mapping", 2)

    had_inferred = False
    clean_regions: dict[str, Any] = {}
    for r_alias, rm in raw_regions.items():
        if not isinstance(rm, dict):
            raise AuditError("invalid_plan_mapping", 2)
        new_cols = []
        for col in rm.get("columns", ()):
            c_copy = dict(col)
            st = c_copy.get("mapping_state")
            if st == "ambiguous":
                raise AuditError("plan_approval", 2, (f"unresolved_ambiguous_mapping:{r_alias}",))
            if st == "inferred_suggestion":
                had_inferred = True
                c_copy.setdefault("original_mapping_state", st)
                if promote_inferred:
                    c_copy["mapping_state"] = "verified_exact"
                    c_copy["requires_user_approval"] = False
            new_cols.append(c_copy)
        rm_copy = dict(rm)
        rm_copy["columns"] = new_cols
        clean_regions[str(r_alias)] = rm_copy

    origin = "explicit_user_approval" if (had_inferred or raw_mapping.get("value_mappings")) else "reused_exact_contract_alias"
    snap: dict[str, Any] = {
        "mapping_schema_version": MAPPING_SCHEMA_VERSION,
        "contract_id": contract.contract_id,
        "contract_version": contract.contract_version,
        "contract_sha256": contract_sha256(contract),
        "source_sha256": source_sha256,
        "approved_regions": sorted(clean_regions.keys()),
        "authorization_scope": dict(authorization_scope),
        "approval_origin": origin,
        "approved": True,
        "approved_by": approved_by,
        "approved_utc": approved_utc or datetime.now(timezone.utc).isoformat(),
        "execution_run_id": execution_run_id,
        "region_mappings": clean_regions,
        "value_mappings": dict(raw_mapping.get("value_mappings") or {}),
    }
    snap["canonical_content_sha256"] = canonical_json_sha256(_mapping_hash_payload(snap))
    return snap


def validate_approved_mapping_snapshot(
    mapping: dict[str, Any] | None,
    *,
    contract: PartnerContract,
    source_sha256: str,
    authorization_scope: dict[str, Any],
    target_region: str | None = None,
) -> dict[str, Any]:
    """Fail closed if a mapping is unapproved, stale, tampered, scope-incompatible, or unbound."""
    if not contract.approved:
        raise AuditError("plan_approval", 2, ("unapproved_partner_contract",))
    if not isinstance(mapping, dict) or mapping.get("approved") is not True:
        raise AuditError("plan_approval", 2, ("unapproved_column_mapping",))

    if mapping.get("source_sha256") != source_sha256:
        raise AuditError("stale_plan", 4, ("mapping_source_sha256_mismatch",))
    if mapping.get("contract_id") is not None and mapping.get("contract_id") != contract.contract_id:
        raise AuditError("plan_approval", 2, ("mapping_contract_id_mismatch",))
    if mapping.get("contract_version") is not None and int(mapping["contract_version"]) != int(contract.contract_version):
        raise AuditError("stale_plan", 4, ("mapping_contract_version_mismatch",))
    if mapping.get("contract_sha256") is not None and mapping.get("contract_sha256") != contract_sha256(contract):
        raise AuditError("stale_plan", 4, ("mapping_contract_sha256_mismatch",))

    if "canonical_content_sha256" in mapping:
        expected_dig = canonical_json_sha256(_mapping_hash_payload(mapping))
        if mapping["canonical_content_sha256"] != expected_dig:
            raise AuditError("tampered_mapping", 4, ("mapping_canonical_hash_mismatch",))

    m_auth = mapping.get("authorization_scope")
    if isinstance(m_auth, dict):
        for flag in ("allow_data_export", "allow_internal_names", "allow_formula_data", "allow_visible_shared_strings"):
            if flag in m_auth and bool(authorization_scope.get(flag)) and not bool(m_auth.get(flag)):
                raise AuditError("plan_approval", 2, (f"mapping_scope_incompatible:{flag}",))
        if m_auth.get("report_policy") and authorization_scope.get("report_policy"):
            if m_auth["report_policy"] != authorization_scope["report_policy"]:
                raise AuditError("plan_approval", 2, ("mapping_report_policy_mismatch",))

    app_regs = mapping.get("approved_regions")
    if target_region is not None and isinstance(app_regs, list) and target_region not in app_regs:
        raise AuditError("plan_approval", 2, (f"unapproved_region_mapping:{target_region}",))

    reg_maps = mapping.get("region_mappings") or {}
    if target_region is not None:
        rm = reg_maps.get(target_region)
        if not rm:
            raise AuditError("plan_approval", 2, (f"missing_region_mapping:{target_region}",))
        for col in rm.get("columns", ()):
            st = col.get("mapping_state")
            if st == "ambiguous":
                raise AuditError("plan_approval", 2, (f"ambiguous_mapping:{target_region}",))
            if st == "inferred_suggestion" and mapping.get("approval_origin") != "explicit_user_approval":
                raise AuditError("plan_approval", 2, (f"inferred_mapping_requires_explicit_approval:{target_region}",))

    return mapping


def validate_partner_contract(raw: dict[str, Any]) -> PartnerContract:
    """Strictly parse and validate a versioned PartnerContract dict."""
    if not isinstance(raw, dict) or raw.get("schema_version") != PARTNER_CONTRACT_SCHEMA:
        raise AuditError("invalid_contract", 2)
    cid = raw.get("contract_id")
    pid = raw.get("partner_id")
    ver = raw.get("contract_version", 1)
    if (
        not isinstance(cid, str) or not cid.strip()
        or not isinstance(pid, str) or not pid.strip()
        or type(ver) is not int or ver < 1
        or type(raw.get("approved", False)) is not bool
    ):
        raise AuditError("invalid_contract", 2)

    p_policy = raw.get("reporting_period_policy", "monthly")
    if p_policy not in ALLOWED_PERIOD_POLICIES:
        raise AuditError("invalid_contract", 2)

    cols_raw = raw.get("columns")
    if not isinstance(cols_raw, list) or not cols_raw or len(cols_raw) > 256:
        raise AuditError("invalid_contract", 2)
    seen_names: set[str] = set()
    cols: list[CanonicalColumnSpec] = []
    for item in cols_raw:
        if not isinstance(item, dict):
            raise AuditError("invalid_contract", 2)
        cname = item.get("canonical_name")
        if not isinstance(cname, str) or not cname.strip() or len(cname) > 128:
            raise AuditError("invalid_contract", 2)
        key_cf = cname.strip().casefold()
        if key_cf in seen_names:
            raise AuditError("invalid_contract", 2)
        seen_names.add(key_cf)
        etype = item.get("expected_type", "text")
        mpol = item.get("missing_policy", "flag")
        if etype not in ALLOWED_CONTRACT_TYPES or mpol not in ALLOWED_MISSING_POLICIES:
            raise AuditError("invalid_contract", 2)
        aliases = tuple(str(a).strip() for a in (item.get("aliases") or ()) if str(a).strip())
        allowed_vals = tuple(str(v) for v in (item.get("allowed_values") or ()))
        cols.append(CanonicalColumnSpec(
            canonical_name=cname.strip(),
            aliases=aliases,
            required=bool(item.get("required", True)),
            expected_type=etype,
            is_key=bool(item.get("is_key", False)),
            allowed_values=allowed_vals,
            missing_policy=mpol,
            currency=item.get("currency"),
            unit_scale=str(item.get("unit_scale", raw.get("unit_scale", "units"))),
            concept_tag=str(item.get("concept_tag", "")),
            value_pattern=item.get("value_pattern"),
        ))

    exp_struct = raw.get("expected_structure") or {}
    q_rules = raw.get("quality_rules") or {}
    app_tx = raw.get("approved_transformations") or []
    hist = raw.get("version_history") or []
    if (
        not isinstance(exp_struct, dict)
        or not isinstance(q_rules, dict)
        or not isinstance(app_tx, list)
        or not isinstance(hist, list)
    ):
        raise AuditError("invalid_contract", 2)

    return PartnerContract(
        contract_id=cid.strip(),
        partner_id=pid.strip(),
        contract_version=ver,
        schema_version=PARTNER_CONTRACT_SCHEMA,
        approved=bool(raw.get("approved", False)),
        business_grain=str(raw.get("business_grain", "one_row_per_record")),
        reporting_period_policy=p_policy,
        currency=raw.get("currency"),
        unit_scale=str(raw.get("unit_scale", "units")),
        expected_structure=dict(exp_struct),
        columns=tuple(cols),
        approved_transformations=tuple(dict(t) for t in app_tx if isinstance(t, dict)),
        quality_rules=dict(q_rules),
        version_history=tuple(dict(h) for h in hist if isinstance(h, dict)),
    )


def load_partner_contract(path: Path) -> PartnerContract:
    """Load and strictly validate a PartnerContract JSON file from local storage."""
    return validate_partner_contract(strict_json(path, "invalid_contract"))


def save_partner_contract(path: Path, contract: PartnerContract) -> Path:
    """Persist validated PartnerContract atomically-safe after local_path verification."""
    local_path(path)
    validated = validate_partner_contract(contract.to_dict())
    json_file(path, validated.to_dict())
    return path


def approve_partner_contract(
    contract: PartnerContract,
    *,
    author: str = "owner",
    summary: str = "contract_approved",
) -> PartnerContract:
    """Return a newly approved copy of a PartnerContract recording approval in version_history."""
    approved_temp = PartnerContract(
        contract_id=contract.contract_id,
        partner_id=contract.partner_id,
        contract_version=contract.contract_version,
        schema_version=contract.schema_version,
        approved=True,
        business_grain=contract.business_grain,
        reporting_period_policy=contract.reporting_period_policy,
        currency=contract.currency,
        unit_scale=contract.unit_scale,
        expected_structure=dict(contract.expected_structure),
        columns=contract.columns,
        approved_transformations=contract.approved_transformations,
        quality_rules=dict(contract.quality_rules),
        version_history=contract.version_history,
    )
    entry = {
        "version": contract.contract_version,
        "action": "approved",
        "author": author,
        "summary": summary,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "contract_sha256": contract_sha256(approved_temp),
    }
    return PartnerContract(
        contract_id=approved_temp.contract_id,
        partner_id=approved_temp.partner_id,
        contract_version=approved_temp.contract_version,
        schema_version=approved_temp.schema_version,
        approved=True,
        business_grain=approved_temp.business_grain,
        reporting_period_policy=approved_temp.reporting_period_policy,
        currency=approved_temp.currency,
        unit_scale=approved_temp.unit_scale,
        expected_structure=dict(approved_temp.expected_structure),
        columns=approved_temp.columns,
        approved_transformations=approved_temp.approved_transformations,
        quality_rules=dict(approved_temp.quality_rules),
        version_history=(*contract.version_history, entry),
    )


def bump_contract_version(
    contract: PartnerContract,
    *,
    columns: tuple[CanonicalColumnSpec, ...] | None = None,
    author: str = "owner",
    summary: str = "contract_updated_requires_reapproval",
) -> PartnerContract:
    """Create next unapproved version of a PartnerContract without mutating the prior approved snapshot."""
    new_ver = contract.contract_version + 1
    entry = {
        "version": new_ver,
        "action": "version_bumped_unapproved",
        "author": author,
        "summary": summary,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "prior_version": contract.contract_version,
        "prior_contract_sha256": contract_sha256(contract),
    }
    return PartnerContract(
        contract_id=contract.contract_id,
        partner_id=contract.partner_id,
        contract_version=new_ver,
        schema_version=contract.schema_version,
        approved=False,
        business_grain=contract.business_grain,
        reporting_period_policy=contract.reporting_period_policy,
        currency=contract.currency,
        unit_scale=contract.unit_scale,
        expected_structure=dict(contract.expected_structure),
        columns=columns if columns is not None else contract.columns,
        approved_transformations=contract.approved_transformations,
        quality_rules=dict(contract.quality_rules),
        version_history=(*contract.version_history, entry),
    )


def generate_fresh_plan_from_contract(
    result: Any,
    source_sha256: str,
    contract: PartnerContract,
    approved_mapping: dict[str, Any],
    selected_regions: list | None = None,
    *,
    auto_approve: bool = False,
) -> dict[str, Any]:
    """Generate a fresh schema=2 transformation plan bound to CURRENT source_sha256 & region geometry.

    Never replays a historical workbook's plan; translates reusable contract rules onto verified mappings.
    """
    if not contract.approved:
        raise AuditError("plan_approval", 2, ("unapproved_partner_contract",))
    if approved_mapping.get("source_sha256") and approved_mapping.get("source_sha256") != source_sha256:
        raise AuditError("stale_plan", 4, ("mapping_source_sha256_mismatch",))
    if not approved_mapping.get("approved"):
        raise AuditError("plan_approval", 2, ("unapproved_column_mapping",))

    resolved = [r for r in (selected_regions or result.regions) if r.resolved and r.rows]
    used_tables: set[str] = {"_model_metadata"}
    steps: list[dict[str, Any]] = []
    region_mappings = approved_mapping.get("region_mappings", {})
    col_by_canon = {c.canonical_name: c for c in contract.columns}

    for reg in resolved:
        rm = region_mappings.get(reg.alias)
        if not rm or reg.formula_count:
            continue
        mappings = rm.get("columns", [])
        if any(m.get("mapping_state") == "ambiguous" for m in mappings):
            raise AuditError("plan_approval", 2, (f"unresolved_ambiguous_mapping:{reg.alias}",))

        used_cols = {"_source_region", "_source_row", "_row_present"}
        rename_dict: dict[str, str] = {}
        key_sql_cols: list[str] = []
        cast_dict: dict[str, str] = {}
        for m in mappings:
            cid = m.get("source_col_id")
            canon = m.get("canonical_name")
            if not cid or not canon:
                continue
            csql = safe_sql_name(canon, used_cols, cid.lower())
            rename_dict[cid] = csql
            spec = col_by_canon.get(canon)
            if spec is not None:
                if spec.is_key:
                    key_sql_cols.append(csql)
                if spec.expected_type in ("number", "currency", "percent"):
                    # Keep safe Decimal cast optional/non-destructive unless approved
                    pass

        tbl_base = safe_sql_name(f"silver_{contract.partner_id}_{reg.alias.replace('/', '_')}", used_tables, f"silver_{len(steps)+1}")
        ren_sid = f"step_{len(steps) + 1:03}"
        steps.append({
            "step_id": ren_sid,
            "op": "rename",
            "regions": [reg.alias],
            "output_name": tbl_base,
            "column_names": rename_dict,
            "contract_id": contract.contract_id,
            "contract_version": contract.contract_version,
            "depends_on": [],
            "lossy": False,
            "approved": bool(auto_approve),
        })

        last_sid = ren_sid
        last_tbl = tbl_base

        if key_sql_cols:
            pk_sid = f"step_{len(steps) + 1:03}"
            steps.append({
                "step_id": pk_sid,
                "op": "validate_key",
                "regions": [reg.alias],
                "input_table": last_tbl,
                "output_name": safe_sql_name(f"{tbl_base}_pk_check", used_tables, f"pk_{len(steps)+1}"),
                "columns": key_sql_cols,
                "depends_on": [last_sid],
                "lossy": False,
                "approved": bool(auto_approve),
            })

        # Instantiate non-source-bound approved transformations bound strictly to this region
        for rule in contract.approved_transformations:
            op = rule.get("op")
            if op == "safe_cast" and isinstance(rule.get("casts"), dict):
                valid_casts = {k: v for k, v in rule["casts"].items() if k in rename_dict.values()}
                if valid_casts:
                    cast_tbl = safe_sql_name(f"{last_tbl}_typed", used_tables, f"cast_{len(steps)+1}")
                    cast_sid = f"step_{len(steps) + 1:03}"
                    steps.append({
                        "step_id": cast_sid,
                        "op": "safe_cast",
                        "regions": [reg.alias],
                        "input_table": last_tbl,
                        "output_name": cast_tbl,
                        "casts": valid_casts,
                        "depends_on": [last_sid],
                        "lossy": bool(rule.get("lossy", False)),
                        "approved": bool(auto_approve and not rule.get("lossy", False)),
                    })
                    last_sid = cast_sid
                    last_tbl = cast_tbl
            elif op == "unpivot" and isinstance(rule.get("value_columns"), list):
                val_cs = [c for c in rule["value_columns"] if c in rename_dict.values()]
                id_cs = [c for c in (rule.get("id_columns") or ()) if c in rename_dict.values()]
                if val_cs:
                    unp_tbl = safe_sql_name(f"{last_tbl}_long", used_tables, f"unp_{len(steps)+1}")
                    unp_sid = f"step_{len(steps) + 1:03}"
                    steps.append({
                        "step_id": unp_sid,
                        "op": "unpivot",
                        "regions": [reg.alias],
                        "input_table": last_tbl,
                        "output_name": unp_tbl,
                        "id_columns": id_cs,
                        "value_columns": val_cs,
                        "period_labels": rule.get("period_labels") or val_cs,
                        "key_column_name": rule.get("key_column_name", "period_label"),
                        "value_column_name": rule.get("value_column_name", "metric_value"),
                        "depends_on": [last_sid],
                        "lossy": False,
                        "approved": bool(auto_approve),
                    })
                    last_sid = unp_sid
                    last_tbl = unp_tbl

    report_policy = getattr(result, "report_policy", "redacted")
    return {
        "schema": 2,
        "source_sha256": source_sha256,
        "contract_id": contract.contract_id,
        "contract_version": contract.contract_version,
        "contract_sha256": contract_sha256(contract),
        "report_policy": report_policy,
        "model_style": "conservative_relational",
        "approved": bool(auto_approve),
        "regions": [r.geometry() for r in resolved],
        "internal_names": result.aliases if report_policy == "internal" else {},
        "steps": steps,
    }
