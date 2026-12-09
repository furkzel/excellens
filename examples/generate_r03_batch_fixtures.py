"""Mandatory 3-partner x 4-period synthetic R03 batch fixtures and independent expected-result oracle."""
from decimal import Decimal
import json
from pathlib import Path
import shutil
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile

from examples.generate_samples import CT, MAIN, MIME, REL, info, inline, rel, rels
from src.contracts import AuthorizationScope
from src.v2.batch import PartnerBatchItemSpec
from src.v2.partner_contracts import CanonicalColumnSpec, PartnerContract, approve_partner_contract, save_partner_contract


def _build_wb(
    path: Path,
    *,
    headers: list[str],
    rows: list[list[tuple[str, str]]],
    start_row: int = 1,
    subheaders: list[str] | None = None,
    hidden_sheet: bool = False,
    hidden_col_b: bool = False,
    sheet_name: str = "PartnerData",
) -> None:
    parts: dict[str, str] = {"_rels/.rels": rels([rel("rWb", "officeDocument", "xl/workbook.xml")])}
    sheets_xml = f'<sheet name="{sheet_name}" sheetId="1" r:id="rS1"/>'
    wb_rels = [rel("rS1", "worksheet", "worksheets/sheet1.xml"), rel("rSt", "styles", "styles.xml")]
    ct_extra = ""
    if hidden_sheet:
        sheets_xml += '<sheet name="ELCANARY_GAMMA_HIDDEN" sheetId="2" state="hidden" r:id="rS2"/>'
        wb_rels.append(rel("rS2", "worksheet", "worksheets/sheet2.xml"))
        parts["xl/worksheets/sheet2.xml"] = f'<worksheet xmlns="{MAIN}"><sheetData><row r="1">{inline("A1", "ELCANARY_GAMMA_SECRET")}</row></sheetData></worksheet>'
        ct_extra = f'<Override PartName="/xl/worksheets/sheet2.xml" ContentType="{MIME}worksheet+xml"/>'

    parts["xl/workbook.xml"] = f'<workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets>{sheets_xml}</sheets></workbook>'
    parts["xl/_rels/workbook.xml.rels"] = rels(wb_rels)
    parts["xl/styles.xml"] = (
        f'<styleSheet xmlns="{MAIN}"><numFmts count="1"><numFmt numFmtId="164" formatCode="&quot;€&quot;#,##0.00"/></numFmts>'
        f'<cellXfs count="3"><xf numFmtId="0"/><xf numFmtId="9"/><xf numFmtId="164"/></cellXfs></styleSheet>'
    )
    xml_rows = [
        f'<row r="{start_row}">' + "".join(inline(f"{chr(65 + i)}{start_row}", h) for i, h in enumerate(headers)) + "</row>"
    ]
    data_start = start_row + 1
    if subheaders:
        xml_rows.append(
            f'<row r="{start_row + 1}">' + "".join(inline(f"{chr(65 + i)}{start_row + 1}", sh) for i, sh in enumerate(subheaders)) + "</row>"
        )
        data_start += 1
    for offset, row_vals in enumerate(rows):
        r_idx = data_start + offset
        cells = []
        for c_i, (kind, val) in enumerate(row_vals):
            coord = f"{chr(65 + c_i)}{r_idx}"
            if kind == "inline":
                cells.append(inline(coord, val))
            elif kind == "num":
                cells.append(f'<c r="{coord}"><v>{val}</v></c>')
            elif kind == "ccy":
                cells.append(f'<c r="{coord}" s="2"><v>{val}</v></c>')
            elif kind == "err":
                cells.append(f'<c r="{coord}" t="e"><v>{val}</v></c>')
            elif kind == "uncached_f":
                cells.append(f'<c r="{coord}"><f>{val}</f></c>')
        xml_rows.append(f'<row r="{r_idx}">{"".join(cells)}</row>')

    cols_xml = '<cols><col min="2" max="2" hidden="1"/></cols>' if hidden_col_b else ""
    parts["xl/worksheets/sheet1.xml"] = f'<worksheet xmlns="{MAIN}">{cols_xml}<sheetData>{"".join(xml_rows)}</sheetData></worksheet>'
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


def create_r03_partner_batch_suite(root: Path) -> dict[str, Any]:
    """Generate mandatory 3-partner x 4-period workbooks, lock file, malformed book, contract, and oracle."""
    wb_dir = root / "inputs"
    wb_dir.mkdir(parents=True, exist_ok=True)

    # Approved canonical EUR partner contract
    contract = approve_partner_contract(
        PartnerContract(
            contract_id="ctr_partner_motor_eur",
            partner_id="MULTI_PARTNER",
            business_grain="one_row_per_policy_txn",
            reporting_period_policy="monthly",
            currency="EUR",
            unit_scale="units",
            columns=(
                CanonicalColumnSpec("policy_id", aliases=("Policy No", "Poliçe No"), required=True, expected_type="identifier", is_key=False, concept_tag="policy_id"),
                CanonicalColumnSpec("written_premium", aliases=("Written Premium", "Yazılan Prim EUR"), required=True, expected_type="currency", concept_tag="written_gross_premium", currency="EUR", unit_scale="units"),
                CanonicalColumnSpec("effective_date", aliases=("Effective Date", "Yürürlük Tarihi"), required=True, expected_type="date", concept_tag="effective_date"),
                CanonicalColumnSpec("status_code", aliases=("Status Code", "Durum Kodu"), required=True, expected_type="text", allowed_values=("ACT", "EXP", "CXL")),
                CanonicalColumnSpec("branch_code", aliases=("Branch Code", "Şube Kodu"), required=False, expected_type="text"),
                CanonicalColumnSpec("region_name", aliases=("Region Name", "Bölge Adı"), required=False, expected_type="text"),
            ),
        ),
        author="r03_owner",
    )
    c_path = root / "ctr_partner_motor_eur.json"
    save_partner_contract(c_path, contract)

    # 1. Alpha 2025-01: clean EUR baseline, leading zeros, precision decimals, legitimate duplicate business row (POL-0001 x2)
    alpha_01_rows: list[list[tuple[str, str]]] = [
        [("inline", "0001"), ("ccy", "100.12500000000000000001"), ("inline", "2025-01-05"), ("inline", "ACT"), ("inline", "BR01"), ("inline", "West")],
        [("inline", "0001"), ("ccy", "100.12500000000000000001"), ("inline", "2025-01-05"), ("inline", "ACT"), ("inline", "BR01"), ("inline", "West")],
    ]
    alpha_01_sum = Decimal("200.25000000000000000002")
    for i in range(3, 15):
        amt = Decimal(f"{200 + i}.50")
        alpha_01_sum += amt
        alpha_01_rows.append([("inline", f"00{i:02}"), ("ccy", str(amt)), ("inline", f"2025-01-{i:02}"), ("inline", ("ACT", "EXP", "CXL")[i % 3]), ("inline", f"BR{(i % 3) + 1:02}"), ("inline", "West")])
    p_a1 = wb_dir / "Alpha_2025_01.xlsx"
    _build_wb(p_a1, headers=["Policy No", "Written Premium", "Effective Date", "Status Code", "Branch Code", "Region Name"], rows=alpha_01_rows)

    # 2. Alpha 2025-02: Turkish aliases, reordered columns, shifted row 4 + 2-row subheader, optional col added, larger values
    alpha_02_rows: list[list[tuple[str, str]]] = []
    alpha_02_sum = Decimal(0)
    for i in range(1, 13):
        amt = Decimal(f"{400 + i}.25")
        alpha_02_sum += amt
        alpha_02_rows.append([
            ("inline", f"2025-02-{i:02}"),
            ("ccy", str(amt)),
            ("inline", f"01{i:02}"),
            ("inline", "ACT"),
            ("inline", "BR01"),
            ("inline", "Central"),
            ("inline", "Agency"),
        ])
    p_a2 = wb_dir / "Alpha_2025_02.xlsx"
    _build_wb(
        p_a2,
        start_row=4,
        headers=["Yürürlük Tarihi", "Yazılan Prim EUR", "Poliçe No", "Durum Kodu", "Şube Kodu", "Bölge Adı", "Channel"],
        subheaders=["Date", "EUR", "Identifier", "Code", "Code", "Category", "Text"],
        rows=alpha_02_rows,
    )

    # 3. Alpha 2025-02 revised submission (same partner+period, distinct SHA & +100.00 adjustment)
    alpha_02_rev_rows = list(alpha_02_rows)
    alpha_02_rev_rows[0] = [("inline", "2025-02-01"), ("ccy", "501.25"), ("inline", "0101"), ("inline", "ACT"), ("inline", "BR01"), ("inline", "Central"), ("inline", "Agency")]
    alpha_02_rev_sum = alpha_02_sum + Decimal("100.00")
    p_a2_rev = wb_dir / "Alpha_2025_02_rev.xlsx"
    _build_wb(
        p_a2_rev,
        start_row=4,
        headers=["Yürürlük Tarihi", "Yazılan Prim EUR", "Poliçe No", "Durum Kodu", "Şube Kodu", "Bölge Adı", "Channel"],
        subheaders=["Date", "EUR", "Identifier", "Code", "Code", "Category", "Text"],
        rows=alpha_02_rev_rows,
    )

    # 4. Alpha 2025-03 duplicate identical content (exact byte copy of Alpha_2025_01.xlsx)
    p_a3_dup = wb_dir / "Alpha_2025_03_identical.xlsx"
    shutil.copy2(p_a1, p_a3_dup)

    # 5. Beta 2025-01: Missing required Effective Date, ambiguous Customer ID + Earned USD, formula error, uncached formula
    beta_01_rows = [
        [("inline", f"CUST-{i:03}"), ("ccy", f"{150 + i}.00"), ("inline", "NEW_STAT"), ("err", "#DIV/0!"), ("uncached_f", "SUM(B2:B5)")]
        for i in range(1, 13)
    ]
    p_b1 = wb_dir / "Beta_2025_01.xlsx"
    _build_wb(p_b1, headers=["Customer ID", "Earned Premium USD", "Status Code", "CheckErr", "UncachedTot"], rows=beta_01_rows)

    # 6. Beta 2025-02: Conflicting FD (BR01 -> North AND South) + expanded rows
    beta_02_rows = [
        [("inline", f"POL-B-{i:03}"), ("ccy", f"{300 + i}.00"), ("inline", f"2025-02-{(i % 20) + 1:02}"), ("inline", "ACT"), ("inline", "BR01"), ("inline", "South" if i == 1 else "North")]
        for i in range(1, 25)
    ]
    p_b2 = wb_dir / "Beta_2025_02.xlsx"
    _build_wb(p_b2, headers=["Policy No", "Written Premium", "Effective Date", "Status Code", "Branch Code", "Region Name"], rows=beta_02_rows)

    # 7. Gamma 2025-01: hidden worksheet + hidden column B -> restricted_scope / fail-closed
    gamma_01_rows = [
        [("inline", f"G-{i:03}"), ("ccy", "90.00"), ("inline", "2025-01-10"), ("inline", "ACT")]
        for i in range(1, 13)
    ]
    p_g1 = wb_dir / "Gamma_2025_01.xlsx"
    _build_wb(p_g1, headers=["Policy No", "Written Premium", "Effective Date", "Status Code"], rows=gamma_01_rows, hidden_sheet=True, hidden_col_b=True)

    # 8. Gamma 2025-02 malformed ZIP (must be quarantined safely without blocking queue)
    p_g2_bad = wb_dir / "Gamma_2025_02_malformed.xlsx"
    p_g2_bad.write_bytes(b"PK\x03\x04corrupted_not_a_real_ooxml_package")

    # 9. Lock file in folder (must be excluded cleanly by discover_batch_inputs)
    p_lock = wb_dir / "~$Alpha_2025_01.xlsx"
    p_lock.write_bytes(b"transient lock")

    auth_int_export = AuthorizationScope(
        allow_internal_names=True,
        allow_data_export=True,
    )
    items = (
        PartnerBatchItemSpec("alpha_2025_01", p_a1, "Partner_Alpha", "2025-01", contract_path=c_path, authorization=auth_int_export),
        PartnerBatchItemSpec("alpha_2025_02", p_a2, "Partner_Alpha", "2025-02", contract_path=c_path, authorization=auth_int_export),
        PartnerBatchItemSpec("alpha_2025_02_rev", p_a2_rev, "Partner_Alpha", "2025-02", contract_path=c_path, authorization=auth_int_export),
        PartnerBatchItemSpec("alpha_2025_03_dup", p_a3_dup, "Partner_Alpha", "2025-03", contract_path=c_path, authorization=auth_int_export),
        PartnerBatchItemSpec("beta_2025_01", p_b1, "Partner_Beta", "2025-01", contract_path=c_path, authorization=AuthorizationScope(allow_internal_names=True)),
        PartnerBatchItemSpec("beta_2025_02", p_b2, "Partner_Beta", "2025-02", contract_path=c_path, authorization=auth_int_export),
        PartnerBatchItemSpec("gamma_2025_01", p_g1, "Partner_Gamma", "2025-01", contract_path=c_path, authorization=AuthorizationScope(allow_internal_names=False)),
        PartnerBatchItemSpec("gamma_2025_02_bad", p_g2_bad, "Partner_Gamma", "2025-02", contract_path=c_path, authorization=AuthorizationScope()),
    )
    expected_submissions = (
        ("Partner_Alpha", "2025-01"),
        ("Partner_Alpha", "2025-02"),
        ("Partner_Alpha", "2025-03"),
        ("Partner_Alpha", "2025-04"),  # intentionally missing!
        ("Partner_Beta", "2025-01"),
        ("Partner_Beta", "2025-02"),
        ("Partner_Gamma", "2025-01"),
        ("Partner_Gamma", "2025-04"),  # intentionally missing!
    )

    manifest_path = root / "batch_manifest.json"
    manifest_path.write_text(
        json.dumps({
            "items": [
                {
                    "item_id": it.item_id,
                    "source_path": str(it.source_path),
                    "partner_id": it.partner_id,
                    "reporting_period": it.reporting_period,
                    "contract_path": str(it.contract_path),
                    "authorization": {
                        "allow_internal_names": it.authorization.allow_internal_names,
                        "allow_data_export": it.authorization.allow_data_export,
                    },
                }
                for it in items
            ]
        }, indent=2),
        encoding="utf-8",
    )

    return {
        "input_dir": wb_dir,
        "manifest_path": manifest_path,
        "contract_path": c_path,
        "items": items,
        "expected_submissions": expected_submissions,
        "oracle": {
            "total_items": 8,
            "excluded_lock_files": ["~$Alpha_2025_01.xlsx"],
            "quarantined_items": ["gamma_2025_02_bad"],
            "identical_content_item": "alpha_2025_03_dup",
            "revised_submission_item": "alpha_2025_02_rev",
            "missing_periods": [("Partner_Alpha", "2025-04"), ("Partner_Gamma", "2025-04")],
            "alpha_01_sum": alpha_01_sum,
            "alpha_02_sum": alpha_02_sum,
            "alpha_02_rev_sum": alpha_02_rev_sum,
        },
    }
