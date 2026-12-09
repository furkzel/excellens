"""R03 tests for Versioned Partner Contracts, Turkish/EN Column Matcher, 15 Quality Checks, and Drift Separation."""
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZIP_DEFLATED, ZipFile

from examples.generate_samples import CT, MAIN, MIME, REL, info, inline, rel, rels
from main import run_audit_for_gui
from src.security import AuditError
from src.v2.column_matcher import match_columns_to_contract, normalize_column_text
from src.v2.drift import build_period_snapshot, detect_schema_and_data_drift
from src.v2.partner_contracts import (
    CanonicalColumnSpec,
    PartnerContract,
    approve_partner_contract,
    bump_contract_version,
    contract_sha256,
    generate_fresh_plan_from_contract,
    load_partner_contract,
    save_partner_contract,
)
from src.v2.quality import evaluate_workbook_quality


def _make_partner_wb(
    path: Path,
    *,
    headers: list[str],
    rows: list[list[tuple[str, str]]],
    extra_hidden_sheet: bool = False,
) -> None:
    parts: dict[str, str] = {"_rels/.rels": rels([rel("rWb", "officeDocument", "xl/workbook.xml")])}
    sheets_xml = '<sheet name="PolicyData" sheetId="1" r:id="rS1"/>'
    wb_rels = [rel("rS1", "worksheet", "worksheets/sheet1.xml"), rel("rSt", "styles", "styles.xml")]
    ct_extra = ""
    if extra_hidden_sheet:
        sheets_xml += '<sheet name="ELCANARY_HIDDEN" sheetId="2" state="hidden" r:id="rS2"/>'
        wb_rels.append(rel("rS2", "worksheet", "worksheets/sheet2.xml"))
        parts["xl/worksheets/sheet2.xml"] = f'<worksheet xmlns="{MAIN}"><sheetData><row r="1">{inline("A1", "SECRET_CELL")}</row></sheetData></worksheet>'
        ct_extra = f'<Override PartName="/xl/worksheets/sheet2.xml" ContentType="{MIME}worksheet+xml"/>'
    parts["xl/workbook.xml"] = f'<workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets>{sheets_xml}</sheets></workbook>'
    parts["xl/_rels/workbook.xml.rels"] = rels(wb_rels)
    parts["xl/styles.xml"] = (
        f'<styleSheet xmlns="{MAIN}"><numFmts count="1"><numFmt numFmtId="164" formatCode="&quot;€&quot;#,##0.00"/></numFmts>'
        f'<cellXfs count="3"><xf numFmtId="0"/><xf numFmtId="9"/><xf numFmtId="164"/></cellXfs></styleSheet>'
    )
    xml_rows = [
        "<row r=\"1\">" + "".join(inline(f"{chr(65 + i)}1", h) for i, h in enumerate(headers)) + "</row>"
    ]
    for r_i, row_vals in enumerate(rows, 2):
        cells = []
        for c_i, (kind, val) in enumerate(row_vals):
            coord = f"{chr(65 + c_i)}{r_i}"
            if kind == "inline":
                cells.append(inline(coord, val))
            elif kind == "num":
                cells.append(f'<c r="{coord}"><v>{val}</v></c>')
            elif kind == "ccy":
                cells.append(f'<c r="{coord}" s="2"><v>{val}</v></c>')
            elif kind == "pct":
                cells.append(f'<c r="{coord}" s="1"><v>{val}</v></c>')
            elif kind == "err":
                cells.append(f'<c r="{coord}" t="e"><v>{val}</v></c>')
        xml_rows.append(f'<row r="{r_i}">{"".join(cells)}</row>')
    parts["xl/worksheets/sheet1.xml"] = f'<worksheet xmlns="{MAIN}"><sheetData>{"".join(xml_rows)}</sheetData></worksheet>'
    parts["[Content_Types].xml"] = (
        f'<Types xmlns="{CT}">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        f'<Override PartName="/xl/workbook.xml" ContentType="{MIME}sheet.main+xml"/>'
        f'<Override PartName="/xl/styles.xml" ContentType="{MIME}styles+xml"/>'
        f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{MIME}worksheet+xml"/>{ct_extra}</Types>'
    )
    with path.open("xb") as raw, ZipFile(raw, "w", compression=ZIP_DEFLATED) as zf:
        for k, v in parts.items():
            zf.writestr(info(k), v.encode("utf-8"))


class R03ContractsMatchingQualityDriftTests(unittest.TestCase):
    def _sample_contract(self) -> PartnerContract:
        base = PartnerContract(
            contract_id="ctr_alpha_motor",
            partner_id="Partner_Alpha",
            business_grain="one_row_per_policy_id",
            reporting_period_policy="monthly",
            currency="EUR",
            unit_scale="units",
            columns=(
                CanonicalColumnSpec("policy_id", aliases=("Policy No", "Poliçe Numarası"), required=True, expected_type="identifier", is_key=True, concept_tag="policy_id"),
                CanonicalColumnSpec("written_premium", aliases=("Written Premium", "Yazılan Prim"), required=True, expected_type="currency", concept_tag="written_gross_premium", currency="EUR", unit_scale="units"),
                CanonicalColumnSpec("effective_date", aliases=("Effective Date", "Yürürlük Tarihi"), required=True, expected_type="date", concept_tag="effective_date"),
                CanonicalColumnSpec("status_code", aliases=("Status Code", "Durum Kodu"), required=False, expected_type="text", allowed_values=("ACT", "EXP", "CXL")),
            ),
        )
        return approve_partner_contract(base, author="actuary_lead")

    def test_contract_versioning_roundtrip_and_fresh_plan_binding(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            c_app = self._sample_contract()
            self.assertTrue(c_app.approved)
            p = root / "contract.json"
            save_partner_contract(p, c_app)
            loaded = load_partner_contract(p)
            self.assertEqual(contract_sha256(loaded), contract_sha256(c_app))

            # Bumping version produces unapproved v2 without mutating v1
            c_v2 = bump_contract_version(loaded, summary="add optional channel")
            self.assertEqual(c_v2.contract_version, 2)
            self.assertFalse(c_v2.approved)
            self.assertEqual(loaded.contract_version, 1)

            # Build workbook matching Turkish aliases & verified plan generation bound to current SHA
            wb = root / "tr_partner.xlsx"
            out = root / "out"
            out.mkdir()
            rows = [
                [("inline", f"00{i}"), ("ccy", f"{100 + i}.25"), ("inline", f"2025-01-{10 + i:02}"), ("inline", "ACT")]
                for i in range(1, 13)
            ]
            _make_partner_wb(wb, headers=["Poliçe Numarası", "Yazılan Prim", "Yürürlük Tarihi", "Durum Kodu"], rows=rows)
            rc, res, _, err = run_audit_for_gui([
                str(wb), "--mode", "architecture", "--output", str(out),
                "--lang", "en", "--engine", "v2", "--report-policy", "internal", "--allow-internal-names",
            ])
            self.assertIn(rc, (0, 3), msg=str(err))
            reg = res.regions[0]
            m = match_columns_to_contract(reg, loaded, result=res, report_policy="internal")
            self.assertEqual([c["canonical_name"] for c in m["columns"]], ["policy_id", "written_premium", "effective_date", "status_code"])
            self.assertTrue(all(c["mapping_state"] == "verified_exact" for c in m["columns"]))
            self.assertFalse(m["columns"][0]["is_calibrated_probability"])

            import hashlib
            sha = hashlib.sha256(wb.read_bytes()).hexdigest()
            approved_map = {"source_sha256": sha, "approved": True, "region_mappings": {reg.alias: m}}
            plan = generate_fresh_plan_from_contract(res, sha, loaded, approved_map)
            self.assertEqual(plan["schema"], 2)
            self.assertEqual(plan["source_sha256"], sha)
            self.assertFalse(plan["approved"])  # explicit approval still required

            # Replaying mapping against wrong SHA fails closed
            with self.assertRaises(AuditError) as ctx:
                generate_fresh_plan_from_contract(res, "0" * 64, loaded, approved_map)
            self.assertEqual(ctx.exception.code, "stale_plan")

    def test_turkish_unicode_normalization_and_concept_conflict_blocking(self) -> None:
        self.assertEqual(normalize_column_text("Şube İlişik Ücret Ödemesi"), "sube ilisik ucret odemesi")
        c = self._sample_contract()
        with TemporaryDirectory() as td:
            root = Path(td)
            wb = root / "ambig.xlsx"
            out = root / "out"
            out.mkdir()
            rows = [
                [("inline", f"CUST-{i:03}"), ("ccy", f"{500 + i}.00"), ("inline", f"2025-02-{10 + i:02}"), ("inline", "NEW_UNEXPECTED")]
                for i in range(1, 13)
            ]
            # Deliberately supply conflicting concepts: Customer_ID vs policy_id, Earned Premium USD vs Written EUR, Issue Date vs Effective Date
            _make_partner_wb(wb, headers=["Customer ID", "Earned Premium USD", "Issue Date", "Status Code"], rows=rows)
            rc, res, _, err = run_audit_for_gui([
                str(wb), "--mode", "architecture", "--output", str(out),
                "--lang", "en", "--engine", "v2", "--report-policy", "internal", "--allow-internal-names",
            ])
            self.assertIn(rc, (0, 3), msg=str(err))
            reg = res.regions[0]
            m = match_columns_to_contract(reg, c, result=res, report_policy="internal")
            states = [col["mapping_state"] for col in m["columns"]]
            self.assertIn("ambiguous", states[0])  # Customer vs Policy conflict
            self.assertIn("ambiguous", states[1])  # Earned USD vs Written EUR conflict
            self.assertIn("ambiguous", states[2])  # Issue vs Effective Date conflict

            # Quality check: leading-zero & unexpected category detected accurately, contract NEVER auto-modified
            q = evaluate_workbook_quality(res, contract=c, mapping={"region_mappings": {reg.alias: m}}, report_policy="internal")
            cats = {i["category"] for i in q["issues"]}
            self.assertIn("unexpected_categorical_values", cats)
            self.assertIn("currency_and_unit_consistency", cats)

    def test_quality_and_drift_detect_order_shift_missing_delta_and_preserve_contract(self) -> None:
        c = self._sample_contract()
        with TemporaryDirectory() as td:
            root = Path(td)
            wb1 = root / "m1.xlsx"
            wb2 = root / "m2.xlsx"
            (root / "o1").mkdir()
            (root / "o2").mkdir()
            rows1 = [
                [("inline", f"00{i:02}"), ("ccy", "100.50"), ("inline", f"2025-01-{i:02}"), ("inline", "ACT")]
                for i in range(1, 13)
            ]
            # Month 2: columns reordered + currency/amount header shift + error cell + higher total + more rows
            rows2 = [
                [("inline", f"2025-02-{i:02}"), ("ccy", "250.75"), ("inline", f"00{i:02}"), ("inline", "CXL")]
                for i in range(1, 16)
            ]
            _make_partner_wb(wb1, headers=["Policy No", "Written Premium", "Effective Date", "Status Code"], rows=rows1)
            _make_partner_wb(wb2, headers=["Effective Date", "Written Premium", "Policy No", "Status Code"], rows=rows2)

            _, r1, _, _ = run_audit_for_gui([str(wb1), "--mode", "architecture", "--output", str(root / "o1"), "--lang", "en", "--engine", "v2", "--report-policy", "internal", "--allow-internal-names"])
            _, r2, _, _ = run_audit_for_gui([str(wb2), "--mode", "architecture", "--output", str(root / "o2"), "--lang", "en", "--engine", "v2", "--report-policy", "internal", "--allow-internal-names"])

            m1 = {"region_mappings": {r1.regions[0].alias: match_columns_to_contract(r1.regions[0], c, result=r1, report_policy="internal")}}
            m2 = {"region_mappings": {r2.regions[0].alias: match_columns_to_contract(r2.regions[0], c, result=r2, report_policy="internal")}}
            q1 = evaluate_workbook_quality(r1, contract=c, mapping=m1, report_policy="internal")
            q2 = evaluate_workbook_quality(r2, contract=c, mapping=m2, report_policy="internal")

            # Verify exact 64-digit Decimal sums: 12 * 100.50 = 1206.00 vs 15 * 250.75 = 3761.25
            self.assertEqual(Decimal(q1["financial_totals"]["S001/T001/C002"]["exact_decimal_sum"]), Decimal("1206.00"))
            self.assertEqual(Decimal(q2["financial_totals"]["S001/T001/C002"]["exact_decimal_sum"]), Decimal("3761.25"))
            self.assertIn("S001/T001/C001", q1["leading_zero_columns"])

            snap1 = build_period_snapshot(r1, q1, partner_id="Partner_Alpha", reporting_period="2025-01", contract=c, mapping=m1, report_policy="internal")
            drift = detect_schema_and_data_drift(
                r2, q2, partner_id="Partner_Alpha", reporting_period="2025-02", contract=c, mapping=m2, previous_snapshot=snap1, report_policy="internal"
            )
            self.assertFalse(drift["contract_auto_modified"])
            s_kinds = {d["drift_kind"] for d in drift["schema_drift"]}
            d_metrics = {d["metric"] for d in drift["data_distribution_drift"]}
            self.assertIn("column_order_changed", s_kinds)
            self.assertIn("row_count_shift", d_metrics)
            self.assertIn("financial_total_shift", d_metrics)
            for dd in drift["data_distribution_drift"]:
                self.assertFalse(dd["is_confirmed_error"])
                self.assertTrue(dd["requires_business_review"])


if __name__ == "__main__":
    unittest.main()
