"""Authorized Bronze/Silver/Gold Batch Consolidation into embedded DuckDB with exact bag & Decimal reconciliation."""
from contextlib import closing
from decimal import Decimal, InvalidOperation, localcontext
import json
from pathlib import Path
import shutil
import sqlite3
from typing import Any

from src.exporter import connect_output, quote_ident, safe_sql_name, source_rows
from src.security import AuditError, local_path
from src.v2.duckdb_engine import DuckDBEngine
from src.v2.partner_contracts import (
    PartnerContract,
    canonical_json_sha256,
    file_sha256,
    load_partner_contract,
    validate_approved_mapping_snapshot,
)
from src.version import version_info

VALID_DISPOSITIONS = frozenset({
    "included",
    "excluded_by_approved_selection",
    "superseded",
    "duplicate_candidate_pending_review",
    "incompatible",
    "restricted",
    "failed",
    "pending_decision",
})


def build_pre_consolidation_coverage(
    cfg: Any,
    outcomes: list[dict[str, Any]],
    mapping_records: list[dict[str, Any]],
    default_contract: PartnerContract | None = None,
) -> list[dict[str, Any]]:
    """Build explicit item-by-item disposition and consolidation coverage records."""
    map_by_item = {m["item_id"]: m for m in mapping_records}
    spec_by_item = {s.item_id: s for s in cfg.items}
    decisions = dict(getattr(cfg, "consolidation_decisions", None) or {})

    # Track duplicate SHAs and repeated (partner_id, reporting_period) among non-failed candidates
    sha_owners: dict[str, list[str]] = {}
    pp_owners: dict[tuple[str, str], list[str]] = {}
    for o in outcomes:
        op_st = o.get("operational_status")
        if op_st in ("completed", "partial"):
            sha = o.get("source_sha256")
            if sha:
                sha_owners.setdefault(sha, []).append(o["item_id"])
            pp_owners.setdefault((o.get("partner_id", ""), o.get("reporting_period", "")), []).append(o["item_id"])

    coverage: list[dict[str, Any]] = []
    for o in outcomes:
        iid = o["item_id"]
        op_st = o.get("operational_status")
        spec = spec_by_item.get(iid)
        dec = decisions.get(iid) or {}
        dec_disp = dec.get("disposition")

        disposition = "pending_decision"
        reason = "awaiting_explicit_consolidation_selection"
        approval_ev: dict[str, Any] | None = None

        if op_st == "restricted":
            disposition = "restricted"
            reason = o.get("error_code") or "restricted_scope"
        elif op_st in ("failed", "quarantined_review", "cancelled", "skipped"):
            disposition = "failed"
            reason = o.get("error_code") or op_st
        elif dec_disp:
            if dec_disp not in VALID_DISPOSITIONS:
                raise AuditError("invalid_plan_operation", 2, (f"invalid_disposition:{dec_disp}",))
            disposition = dec_disp
            reason = str(dec.get("reason") or f"explicit_owner_decision:{dec_disp}")
            approval_ev = {
                "approved_by": dec.get("approved_by") or "owner",
                "approved_utc": dec.get("approved_utc"),
                "reason": reason,
            }
        else:
            has_sqlite = bool(
                o.get("artifact_dir") and Path(o["artifact_dir"], "extracted", "tables.sqlite").is_file()
            )
            sub_cls = o.get("submission_classification", "unique_submission")
            sha = o.get("source_sha256") or ""
            pp_key = (o.get("partner_id", ""), o.get("reporting_period", ""))
            is_dup_conflict = len(sha_owners.get(sha, [])) > 1 or sub_cls == "identical_content_duplicate_submission"
            is_rev_conflict = len(pp_owners.get(pp_key, [])) > 1 or sub_cls == "revised_submission"

            if not has_sqlite:
                disposition = "excluded_by_approved_selection" if not getattr(cfg, "allow_consolidation", False) else "pending_decision"
                reason = "no_canonical_export_artifact"
            elif spec is not None and not spec.authorization.allow_data_export:
                disposition = "restricted"
                reason = "item_export_not_authorized"
            elif is_dup_conflict or is_rev_conflict:
                disposition = "duplicate_candidate_pending_review"
                reason = (
                    "revised_submission_requires_explicit_disposition"
                    if is_rev_conflict
                    else "identical_content_duplicate_requires_explicit_disposition"
                )
            else:
                m_rec = map_by_item.get(iid) or {}
                c_obj = (
                    load_partner_contract(spec.contract_path)
                    if (spec is not None and spec.contract_path is not None)
                    else default_contract
                )
                if getattr(cfg, "allow_consolidation", False) and c_obj and c_obj.approved and m_rec.get("approved"):
                    disposition = "included"
                    reason = "approved_contract_mapping_and_unique_submission"
                    approval_ev = {
                        "approval_origin": m_rec.get("approval_origin") or "explicit_user_approval",
                        "approved_by": m_rec.get("approved_by"),
                        "canonical_content_sha256": m_rec.get("canonical_content_sha256"),
                    }
                else:
                    disposition = "pending_decision"
                    reason = "contract_or_mapping_approval_pending"

        coverage.append({
            "item_id": iid,
            "partner_id": o.get("partner_id"),
            "reporting_period": o.get("reporting_period"),
            "source_sha256": o.get("source_sha256"),
            "operational_status": op_st,
            "submission_classification": o.get("submission_classification"),
            "disposition": disposition,
            "reason": reason,
            "approval_evidence": approval_ev,
            "included_in_gold": disposition == "included" and bool(getattr(cfg, "allow_consolidation", False)),
        })
    return coverage


def consolidate_batch_outputs(
    *,
    cfg: Any,
    outcomes: list[dict[str, Any]],
    mapping_records: list[dict[str, Any]],
    default_contract: PartnerContract | None = None,
    cancellation: Any = None,
    run_id: str | None = None,
    input_manifest_sha256: str | None = None,
) -> dict[str, Any]:
    """Consolidate authorized verified batch items into ONE DuckDB (and optional SQLite/Parquet)."""
    if not getattr(cfg, "allow_consolidation", False) or not getattr(cfg, "allow_data_export", False):
        raise AuditError("export_permission", 2, ("consolidation_not_authorized",))

    out_root: Path = cfg.output_root
    local_path(out_root)
    cons_dir = out_root / "consolidated"
    tmp_dir = out_root / ".cons_stage"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    duck_tmp = tmp_dir / ".duck_tmp"
    duck_tmp.mkdir(parents=True, exist_ok=True)

    pre_cov = build_pre_consolidation_coverage(cfg, outcomes, mapping_records, default_contract=default_contract)
    # Fail closed if ANY exported candidate has an unresolved duplicate/revision conflict!
    for cov_item in pre_cov:
        if cov_item["disposition"] == "duplicate_candidate_pending_review":
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise AuditError("disposition_required", 2, (f"unresolved_conflict:{cov_item['item_id']}",))

    cov_by_item = {c["item_id"]: c for c in pre_cov}
    map_by_item = {m["item_id"]: m for m in mapping_records}
    spec_by_item = {s.item_id: s for s in cfg.items}
    eligible = [
        o for o in outcomes
        if o.get("operational_status") in ("completed", "partial")
        and cov_by_item[o["item_id"]]["disposition"] not in ("excluded_by_approved_selection", "superseded", "restricted", "failed")
        and o.get("artifact_dir")
        and Path(o["artifact_dir"], "extracted", "tables.sqlite").is_file()
    ]
    if not eligible:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return {
            "authorized": True,
            "status": "no_exported_items",
            "run_id": run_id,
            "parent_job_id": cfg.job_id,
            "input_manifest_sha256": input_manifest_sha256,
            "pre_consolidation_coverage": pre_cov,
            "bronze_tables": [],
            "silver_tables": [],
            "gold_tables": [],
            "reconciliations": [],
            "duckdb_file": None,
            "auto_deduplication_applied": False,
        }

    duck_path = tmp_dir / "consolidated_model.duckdb"
    bronze_tables: list[dict[str, Any]] = []
    silver_tables: list[dict[str, Any]] = []
    gold_tables: list[dict[str, Any]] = []
    reconciliations: list[dict[str, Any]] = []
    lineage_rows: list[dict[str, Any]] = []
    silver_by_contract: dict[str, list[dict[str, Any]]] = {}
    used_tables: set[str] = {"_consolidation_manifest", "_gold_lineage"}
    total_measures_dec: dict[str, Decimal] = {}
    per_period_measures_dec: dict[tuple[str, str, str, str], Decimal] = {}

    try:
        import polars as pl

        with DuckDBEngine(
            duck_path,
            threads=getattr(cfg.limits, "threads", 4) if hasattr(cfg.limits, "threads") else 4,
            memory_limit_mb=512,
            temp_directory=duck_tmp,
        ) as duck:
            for item_out in eligible:
                if cancellation is not None:
                    cancellation.check()
                iid = item_out["item_id"]
                spec = spec_by_item[iid]
                if not spec.authorization.allow_data_export:
                    raise AuditError("export_permission", 2, (f"item_export_not_authorized:{iid}",))

                contract: PartnerContract | None = (
                    load_partner_contract(spec.contract_path) if spec.contract_path is not None else default_contract
                )
                mapping = map_by_item.get(iid)
                if contract is None or not contract.approved:
                    raise AuditError("plan_approval", 2, (f"contract_approval_required:{iid}",))
                if mapping is None:
                    raise AuditError("plan_approval", 2, (f"mapping_approval_required:{iid}",))

                runtime_auth = {
                    "report_policy": cfg.report_policy,
                    "allow_internal_names": bool(spec.authorization.allow_internal_names or cfg.report_policy == "internal"),
                    "allow_data_export": bool(spec.authorization.allow_data_export and cfg.allow_data_export),
                    "allow_formula_data": bool(spec.authorization.allow_formula_data),
                    "allow_visible_shared_strings": bool(spec.authorization.allow_visible_shared_strings),
                }

                canon_sqlite = Path(item_out["artifact_dir"]) / "extracted" / "tables.sqlite"
                src_map_p = Path(item_out["artifact_dir"]) / "documentation" / "source_mapping.json"
                val_p = Path(item_out["artifact_dir"]) / "documentation" / "validation.json"
                if not src_map_p.is_file() or not val_p.is_file():
                    continue
                src_map_data = json.loads(src_map_p.read_text(encoding="utf-8"))
                val_data = json.loads(val_p.read_text(encoding="utf-8"))
                val_regions = val_data.get("regions", {})

                with closing(sqlite3.connect(str(canon_sqlite))) as sdb:
                    for reg_meta in src_map_data.get("regions", ()):
                        reg_alias = reg_meta.get("id") or ""
                        if not reg_alias or reg_alias not in val_regions:
                            continue

                        validate_approved_mapping_snapshot(
                            mapping,
                            contract=contract,
                            source_sha256=item_out.get("source_sha256") or "",
                            authorization_scope=runtime_auth,
                            target_region=reg_alias,
                        )

                        rm = mapping.get("region_mappings", {}).get(reg_alias)
                        col_map_list = [m for m in rm.get("columns", ()) if m.get("canonical_name")]
                        if not col_map_list:
                            continue
                        width = int(reg_meta["right"]) - int(reg_meta["left"]) + 1
                        expected_rc = int(val_regions[reg_alias]["rows"])

                        bronze_name = safe_sql_name(f"bronze_{iid}_{reg_alias.replace('/', '_')}", used_tables, f"b_{len(bronze_tables)+1}")
                        raw_col_names = [f"c_{k:03}" for k in range(1, width + 1)]
                        b_defs = [
                            ("_batch_job_id", "VARCHAR NOT NULL"),
                            ("_item_id", "VARCHAR NOT NULL"),
                            ("_source_sha256", "VARCHAR NOT NULL"),
                            ("_partner_id", "VARCHAR NOT NULL"),
                            ("_reporting_period", "VARCHAR NOT NULL"),
                            ("_source_region", "VARCHAR NOT NULL"),
                            ("_source_row", "BIGINT NOT NULL"),
                            ("_row_present", "TINYINT NOT NULL"),
                        ] + [(cn, "VARCHAR") for cn in raw_col_names]
                        duck.create_typed_table(bronze_name, b_defs)

                        p_cols = [c[0] for c in b_defs]
                        p_schema = {
                            "_batch_job_id": pl.String,
                            "_item_id": pl.String,
                            "_source_sha256": pl.String,
                            "_partner_id": pl.String,
                            "_reporting_period": pl.String,
                            "_source_region": pl.String,
                            "_source_row": pl.Int64,
                            "_row_present": pl.Int8,
                            **{cn: pl.String for cn in raw_col_names},
                        }
                        buf: dict[str, list[Any]] = {c: [] for c in p_cols}
                        bronze_dec_sums: dict[str, Decimal] = {cn: Decimal(0) for cn in raw_col_names}
                        with closing(source_rows(sdb, reg_alias)) as cur:
                            for row_num, present, payload in cur:
                                by_c = {cell[0]: cell for cell in json.loads(payload)}
                                buf["_batch_job_id"].append(cfg.job_id)
                                buf["_item_id"].append(iid)
                                buf["_source_sha256"].append(item_out.get("source_sha256") or "")
                                buf["_partner_id"].append(item_out["partner_id"])
                                buf["_reporting_period"].append(item_out["reporting_period"])
                                buf["_source_region"].append(reg_alias)
                                buf["_source_row"].append(int(row_num))
                                buf["_row_present"].append(int(present))
                                for col_i, cn in enumerate(raw_col_names, 1):
                                    cell = by_c.get(col_i)
                                    if cell is None or cell[1] == "blank":
                                        buf[cn].append(None)
                                    else:
                                        kind = cell[1]
                                        val = cell[2] if kind == "text" else (cell[4] if cell[4] is not None else cell[2])
                                        if val is not None and kind in ("number", "currency", "percent"):
                                            with localcontext() as ctx:
                                                ctx.prec = 64
                                                try:
                                                    bronze_dec_sums[cn] += Decimal(str(val))
                                                except (InvalidOperation, ValueError):
                                                    pass
                                        buf[cn].append(None if val is None else str(val))
                                if len(buf["_source_row"]) >= 8192:
                                    duck.insert_polars(bronze_name, pl.DataFrame(buf, schema=p_schema))
                                    for lst in buf.values():
                                        lst.clear()
                            if buf["_source_row"]:
                                duck.insert_polars(bronze_name, pl.DataFrame(buf, schema=p_schema))

                        b_cnt = duck.exact_row_count(bronze_name)
                        if b_cnt != expected_rc:
                            raise AuditError("export_row_mismatch", 4, (f"bronze_row_mismatch:{bronze_name}",))
                        bronze_tables.append({
                            "table_name": bronze_name,
                            "item_id": iid,
                            "partner_id": item_out["partner_id"],
                            "reporting_period": item_out["reporting_period"],
                            "source_region": reg_alias,
                            "rows": b_cnt,
                        })

                        # Silver layer: approved canonical rename + optional value_mappings preserving provenance
                        silver_name = safe_sql_name(f"silver_{iid}_{reg_alias.replace('/', '_')}", used_tables, f"s_{len(silver_tables)+1}")
                        used_scols = {
                            "_batch_job_id", "_item_id", "_source_sha256", "_partner_id",
                            "_reporting_period", "_source_region", "_source_row", "_row_present",
                        }
                        canon_proj: list[str] = []
                        silver_col_list: list[str] = []
                        spec_by_cn = {c.canonical_name: c for c in contract.columns}
                        silver_measures: dict[str, Decimal] = {}
                        val_mappings = mapping.get("value_mappings", {})
                        mapped_cnames: set[str] = set()

                        for m in col_map_list:
                            cid = m["source_col_id"]
                            canon = m["canonical_name"]
                            c_idx = int(cid[1:])
                            raw_cn = f"c_{c_idx:03}"
                            target_sql = safe_sql_name(canon, used_scols, raw_cn)
                            mapped_cnames.add(target_sql)
                            silver_col_list.append(target_sql)
                            expr = quote_ident(raw_cn)
                            if canon in val_mappings and isinstance(val_mappings[canon], dict) and val_mappings[canon]:
                                whens = " ".join(
                                    f"WHEN {expr} = '{str(k).replace(chr(39), chr(39)*2)}' THEN '{str(v).replace(chr(39), chr(39)*2)}'"
                                    for k, v in val_mappings[canon].items()
                                )
                                expr = f"(CASE {whens} ELSE {expr} END)"
                            canon_proj.append(f"{expr} AS {quote_ident(target_sql)}")
                            cspec = spec_by_cn.get(canon)
                            if cspec and cspec.expected_type in ("number", "currency"):
                                silver_measures[target_sql] = bronze_dec_sums.get(raw_cn, Decimal(0))

                        for cspec in contract.columns:
                            csql = safe_sql_name(cspec.canonical_name, set(), cspec.canonical_name)
                            if csql not in mapped_cnames:
                                if cspec.required:
                                    raise AuditError("invalid_plan_mapping", 4, (f"missing_required:{iid}:{cspec.canonical_name}",))
                                silver_col_list.append(csql)
                                canon_proj.append(f"CAST(NULL AS VARCHAR) AS {quote_ident(csql)}")
                                if cspec.expected_type in ("number", "currency"):
                                    silver_measures[csql] = Decimal(0)

                        meta_cols_b = [
                            "_batch_job_id", "_item_id", "_source_sha256", "_partner_id",
                            "_reporting_period", "_source_region", "_source_row", "_row_present",
                        ]
                        meta_proj = ", ".join(quote_ident(c) for c in meta_cols_b)
                        src_select_sql = f"SELECT {meta_proj}, {', '.join(canon_proj)} FROM {quote_ident(bronze_name)}"
                        duck.conn.execute(f"CREATE TABLE {quote_ident(silver_name)} AS {src_select_sql}")
                        s_cnt = duck.exact_row_count(silver_name)
                        if s_cnt != b_cnt:
                            raise AuditError("export_row_mismatch", 4, (f"silver_row_mismatch:{silver_name}",))

                        # Independent Bronze-to-Silver value & coordinate equivalence via bidirectional EXCEPT ALL
                        silver_sel_sql = (
                            f"SELECT {meta_proj}, {', '.join(quote_ident(c) for c in silver_col_list)} "
                            f"FROM {quote_ident(silver_name)}"
                        )
                        bs_miss = int(duck.conn.execute(f"SELECT COUNT(*) FROM (({src_select_sql}) EXCEPT ALL ({silver_sel_sql}))").fetchone()[0])
                        bs_extra = int(duck.conn.execute(f"SELECT COUNT(*) FROM (({silver_sel_sql}) EXCEPT ALL ({src_select_sql}))").fetchone()[0])
                        if bs_miss != 0 or bs_extra != 0:
                            raise AuditError("export_row_mismatch", 4, (f"bronze_to_silver_value_mismatch:{silver_name}",))

                        # Reconcile exact 64-digit Decimal measure sums per item/partner/period/measure
                        for m_col, b_sum in silver_measures.items():
                            got_s = duck.conn.execute(
                                f"SELECT {quote_ident(m_col)} FROM {quote_ident(silver_name)} WHERE {quote_ident(m_col)} IS NOT NULL"
                            ).fetchall()
                            act_s = Decimal(0)
                            with localcontext() as ctx:
                                ctx.prec = 64
                                for (gv,) in got_s:
                                    if gv:
                                        act_s += Decimal(str(gv))
                            if act_s != b_sum:
                                raise AuditError("export_row_mismatch", 4, (f"silver_decimal_mismatch:{silver_name}.{m_col}",))
                            total_measures_dec[f"{contract.contract_id}.{m_col}"] = (
                                total_measures_dec.get(f"{contract.contract_id}.{m_col}", Decimal(0)) + act_s
                            )
                            pk_pp = (contract.contract_id, item_out["partner_id"], item_out["reporting_period"], m_col)
                            per_period_measures_dec[pk_pp] = per_period_measures_dec.get(pk_pp, Decimal(0)) + act_s

                        silver_entry = {
                            "table_name": silver_name,
                            "item_id": iid,
                            "partner_id": item_out["partner_id"],
                            "reporting_period": item_out["reporting_period"],
                            "contract_id": contract.contract_id,
                            "currency": contract.currency,
                            "unit_scale": contract.unit_scale,
                            "business_grain": contract.business_grain,
                            "columns": silver_col_list,
                            "rows": s_cnt,
                            "measure_sums": {k: str(v) for k, v in silver_measures.items()},
                        }
                        silver_tables.append(silver_entry)
                        silver_by_contract.setdefault(contract.contract_id, []).append(silver_entry)
                        cov_by_item[iid]["included_in_gold"] = True
                        cov_by_item[iid]["disposition"] = "included"
                        cov_by_item[iid]["approval_evidence"] = {
                            "approval_origin": mapping.get("approval_origin") or "explicit_user_approval",
                            "approved_by": mapping.get("approved_by"),
                            "contract_id": contract.contract_id,
                            "contract_version": contract.contract_version,
                            "canonical_content_sha256": mapping.get("canonical_content_sha256"),
                        }
                        lineage_rows.append({
                            "bronze": bronze_name,
                            "silver": silver_name,
                            "item_id": iid,
                            "partner_id": item_out["partner_id"],
                            "reporting_period": item_out["reporting_period"],
                            "source_sha256": item_out.get("source_sha256"),
                            "source_region": reg_alias,
                            "rows": s_cnt,
                            "approval_origin": mapping.get("approval_origin") or "explicit_user_approval",
                        })
                        reconciliations.append({
                            "level": "bronze_to_silver",
                            "item_id": iid,
                            "partner_id": item_out["partner_id"],
                            "reporting_period": item_out["reporting_period"],
                            "expected_rows": b_cnt,
                            "observed_rows": s_cnt,
                            "bag_equivalence_verified": True,
                            "measure_totals": {k: str(v) for k, v in silver_measures.items()},
                            "passed": True,
                        })

            # Gold layer: UNION ALL compatible Silver tables sharing contract + currency + unit_scale + grain
            duck.create_typed_table("_gold_lineage", [
                ("gold_table", "VARCHAR NOT NULL"),
                ("bronze_table", "VARCHAR NOT NULL"),
                ("silver_table", "VARCHAR NOT NULL"),
                ("item_id", "VARCHAR NOT NULL"),
                ("partner_id", "VARCHAR NOT NULL"),
                ("reporting_period", "VARCHAR NOT NULL"),
                ("source_sha256", "VARCHAR"),
                ("source_region", "VARCHAR NOT NULL"),
                ("rows", "BIGINT NOT NULL"),
                ("approval_origin", "VARCHAR"),
            ])
            for cid, s_list in silver_by_contract.items():
                ref = s_list[0]
                for other in s_list[1:]:
                    if (
                        other["currency"] != ref["currency"]
                        or other["unit_scale"] != ref["unit_scale"]
                        or other["business_grain"] != ref["business_grain"]
                    ):
                        raise AuditError("incompatible_consolidation", 4, (f"currency_or_grain_mismatch:{cid}",))
                gold_name = safe_sql_name(f"gold_{cid}", used_tables, f"gold_{len(gold_tables)+1}")
                aligned_cols = sorted(set().union(*(s["columns"] for s in s_list)))
                meta_cols = [
                    "_batch_job_id", "_item_id", "_source_sha256", "_partner_id",
                    "_reporting_period", "_source_region", "_source_row", "_row_present",
                ]
                unions = []
                for s_rec in s_list:
                    s_set = set(s_rec["columns"])
                    sel_exprs = [quote_ident(mc) for mc in meta_cols] + [
                        quote_ident(ac) if ac in s_set else f"CAST(NULL AS VARCHAR) AS {quote_ident(ac)}"
                        for ac in aligned_cols
                    ]
                    unions.append(f"SELECT {', '.join(sel_exprs)} FROM {quote_ident(s_rec['table_name'])}")
                union_sql = " UNION ALL ".join(unions)
                duck.conn.execute(f"CREATE TABLE {quote_ident(gold_name)} AS {union_sql}")

                expected_gold_rows = sum(s["rows"] for s in s_list)
                actual_gold_rows = duck.exact_row_count(gold_name)
                if actual_gold_rows != expected_gold_rows:
                    raise AuditError("export_row_mismatch", 4, (f"gold_row_mismatch:{gold_name}",))

                # Full Silver-to-Gold bidirectional bag-equivalence check (catches swaps, drops, duplicates, offsetting deltas)
                gold_proj_sql = f"SELECT {', '.join(quote_ident(c) for c in [*meta_cols, *aligned_cols])} FROM {quote_ident(gold_name)}"
                sg_miss = int(duck.conn.execute(f"SELECT COUNT(*) FROM (({union_sql}) EXCEPT ALL ({gold_proj_sql}))").fetchone()[0])
                sg_extra = int(duck.conn.execute(f"SELECT COUNT(*) FROM (({gold_proj_sql}) EXCEPT ALL ({union_sql}))").fetchone()[0])
                if sg_miss != 0 or sg_extra != 0:
                    raise AuditError("export_row_mismatch", 4, (f"silver_to_gold_bag_mismatch:{gold_name}",))

                # Reconcile Gold financial measures overall & per partner + period + measure
                gold_measures: dict[str, str] = {}
                for k_m, exp_d in total_measures_dec.items():
                    if not k_m.startswith(f"{cid}."):
                        continue
                    m_col = k_m.split(".", 1)[1]
                    if m_col in aligned_cols:
                        got_g = duck.conn.execute(
                            f"SELECT {quote_ident(m_col)} FROM {quote_ident(gold_name)} WHERE {quote_ident(m_col)} IS NOT NULL"
                        ).fetchall()
                        act_g = Decimal(0)
                        with localcontext() as ctx:
                            ctx.prec = 64
                            for (gv,) in got_g:
                                if gv:
                                    act_g += Decimal(str(gv))
                        if act_g != exp_d:
                            raise AuditError("export_row_mismatch", 4, (f"gold_decimal_mismatch:{gold_name}.{m_col}",))
                        gold_measures[m_col] = str(act_g)

                partner_period_reconciled: list[dict[str, Any]] = []
                for (p_cid, p_pid, p_per, p_mcol), exp_pp_d in sorted(per_period_measures_dec.items()):
                    if p_cid != cid or p_mcol not in aligned_cols:
                        continue
                    got_pp = duck.conn.execute(
                        f"SELECT {quote_ident(p_mcol)} FROM {quote_ident(gold_name)} "
                        "WHERE _partner_id = ? AND _reporting_period = ? AND "
                        f"{quote_ident(p_mcol)} IS NOT NULL",
                        [p_pid, p_per],
                    ).fetchall()
                    act_pp = Decimal(0)
                    with localcontext() as ctx:
                        ctx.prec = 64
                        for (gv,) in got_pp:
                            if gv:
                                act_pp += Decimal(str(gv))
                    if act_pp != exp_pp_d:
                        raise AuditError("export_row_mismatch", 4, (f"gold_period_decimal_mismatch:{p_pid}:{p_per}:{p_mcol}",))
                    partner_period_reconciled.append({
                        "partner_id": p_pid,
                        "reporting_period": p_per,
                        "measure": p_mcol,
                        "expected_decimal": str(exp_pp_d),
                        "observed_decimal": str(act_pp),
                        "passed": True,
                    })

                for lr in lineage_rows:
                    if lr["silver"] in {s["table_name"] for s in s_list}:
                        lr["gold"] = gold_name
                        duck.conn.execute(
                            "INSERT INTO _gold_lineage VALUES (?,?,?,?,?,?,?,?,?,?)",
                            [
                                gold_name, lr["bronze"], lr["silver"], lr["item_id"],
                                lr["partner_id"], lr["reporting_period"], lr.get("source_sha256"),
                                lr["source_region"], lr["rows"], lr.get("approval_origin"),
                            ],
                        )

                gold_tables.append({
                    "table_name": gold_name,
                    "contract_id": cid,
                    "currency": ref["currency"],
                    "unit_scale": ref["unit_scale"],
                    "business_grain": ref["business_grain"],
                    "columns": aligned_cols,
                    "rows": actual_gold_rows,
                    "measure_totals": gold_measures,
                    "bag_equivalence_verified": True,
                })
                reconciliations.append({
                    "level": "silver_to_gold",
                    "contract_id": cid,
                    "expected_rows": expected_gold_rows,
                    "observed_rows": actual_gold_rows,
                    "bag_equivalence_verified": True,
                    "measure_totals": gold_measures,
                    "partner_period_measures": partner_period_reconciled,
                    "passed": True,
                })
            duck.commit()

            # Optional Parquet & SQLite outputs ONLY when requested
            parquet_files: list[str] = []
            parquet_sha256s: dict[str, str] = {}
            if getattr(cfg, "export_parquet", False):
                for g in gold_tables:
                    rel_arr = duck.conn.sql(f"SELECT * FROM {quote_ident(g['table_name'])}").to_arrow_table()
                    pq_p = tmp_dir / f"{g['table_name']}.parquet"
                    pl.from_arrow(rel_arr).write_parquet(pq_p)
                    rel_pq = f"consolidated/{pq_p.name}"
                    parquet_files.append(rel_pq)
                    parquet_sha256s[rel_pq] = file_sha256(pq_p)

            sqlite_file = None
            sqlite_sha256 = None
            if getattr(cfg, "model_sqlite", False):
                sqlite_file = "consolidated/data_model.sqlite"
                sq_path = tmp_dir / "data_model.sqlite"
                with closing(connect_output(sq_path, cfg.limits)) as sq_db:
                    for g in gold_tables:
                        qt = quote_ident(g["table_name"])
                        t_info = duck.conn.execute(f"PRAGMA table_info({qt})").fetchall()
                        all_c = [r[1] for r in t_info]
                        c_ddl = ", ".join(
                            f"{quote_ident(c)} INTEGER" if c in ("_source_row", "_row_present") else f"{quote_ident(c)} TEXT"
                            for c in all_c
                        )
                        sq_db.execute(f"CREATE TABLE {qt} ({c_ddl})")
                        rows_d = duck.conn.execute(f"SELECT {', '.join(quote_ident(c) for c in all_c)} FROM {qt}").fetchall()
                        if rows_d:
                            ph = ", ".join("?" for _ in all_c)
                            sq_db.executemany(
                                f"INSERT INTO {qt} VALUES ({ph})",
                                [tuple(str(v) if isinstance(v, Decimal) else v for v in r) for r in rows_d],
                            )
                    sq_db.commit()
                sqlite_sha256 = file_sha256(sq_path)

        shutil.rmtree(duck_tmp, ignore_errors=True)
        # Atomic swap of staging dir -> consolidated/
        if cons_dir.exists():
            shutil.rmtree(cons_dir)
        tmp_dir.replace(cons_dir)
    except BaseException:
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
        raise

    cons_summary = {
        "authorized": True,
        "status": "completed",
        "run_id": run_id,
        "parent_job_id": cfg.job_id,
        "input_manifest_sha256": input_manifest_sha256,
        "versions": version_info(),
        "duckdb_file": "consolidated/consolidated_model.duckdb",
        "duckdb_sha256": file_sha256(cons_dir / "consolidated_model.duckdb"),
        "sqlite_file": sqlite_file,
        "sqlite_sha256": sqlite_sha256,
        "parquet_files": parquet_files,
        "parquet_sha256s": parquet_sha256s,
        "lineage_table": "_gold_lineage",
        "pre_consolidation_coverage": pre_cov,
        "bronze_tables": bronze_tables,
        "silver_tables": silver_tables,
        "gold_tables": gold_tables,
        "reconciliations": reconciliations,
        "lineage": lineage_rows,
        "auto_deduplication_applied": False,
    }
    cons_summary["canonical_content_sha256"] = canonical_json_sha256({
        "run_id": run_id,
        "parent_job_id": cfg.job_id,
        "duckdb_sha256": cons_summary["duckdb_sha256"],
        "sqlite_sha256": sqlite_sha256,
        "parquet_sha256s": parquet_sha256s,
        "gold_tables": gold_tables,
        "pre_consolidation_coverage": pre_cov,
    })
    return cons_summary
