"""R02 tests for Versioned Transformation Plan v2 DAG operations, security gates, SQLite opt-in, and Fixtures A/B/C E2E."""
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZIP_DEFLATED, ZipFile

import duckdb

from examples.generate_r02_fixtures import (
    write_fixture_b_large_relational,
    write_fixture_c_adversarial,
)
from examples.generate_samples import CT, MAIN, MIME, REL, info, inline, rel, rels
from main import run_audit_for_gui


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run_arch(wb: Path, out: Path, *, internal: bool = False):
    out.mkdir(parents=True, exist_ok=True)
    argv = [str(wb), "--mode", "architecture", "--output", str(out), "--lang", "en", "--engine", "v2"]
    if internal:
        argv += ["--report-policy", "internal", "--allow-internal-names"]
    return run_audit_for_gui(argv)


def _run_export(
    wb: Path,
    out: Path,
    *,
    internal: bool = False,
    duckdb_flag: bool = True,
    model_sqlite: bool = False,
    plan_path: Path | None = None,
    allow_visible_sst: bool = False,
    allow_formula_data: bool = False,
    regions: list[str] | None = None,
):
    out.mkdir(parents=True, exist_ok=True)
    argv = [
        str(wb),
        "--mode", "export",
        "--output", str(out),
        "--lang", "en",
        "--engine", "v2",
        "--allow-data-export",
    ]
    if internal:
        argv += ["--report-policy", "internal", "--allow-internal-names"]
    if duckdb_flag:
        argv.append("--export-duckdb")
    if model_sqlite:
        argv.append("--model-sqlite")
    if plan_path is not None:
        argv += ["--plan", str(plan_path)]
    if allow_visible_sst:
        argv.append("--allow-visible-shared-strings")
    if allow_formula_data:
        argv.append("--allow-formula-data")
    for r in (regions or ()):
        argv += ["--region", r]
    return run_audit_for_gui(argv)


def _write_dag_test_workbook(path: Path) -> None:
    """Create deterministic workbook for exercising all 9 Plan v2 operations with bag-semantics duplicates."""
    parts: dict[str, str] = {}
    parts["_rels/.rels"] = rels([rel("rWb", "officeDocument", "xl/workbook.xml")])
    parts["xl/workbook.xml"] = (
        f'<workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets>'
        f'<sheet name="FactsA" sheetId="1" r:id="rS1"/>'
        f'<sheet name="FactsB" sheetId="2" r:id="rS2"/>'
        f'<sheet name="DimCat" sheetId="3" r:id="rS3"/>'
        f'<sheet name="MonthlyWide" sheetId="4" r:id="rS4"/>'
        f'</sheets></workbook>'
    )
    parts["xl/_rels/workbook.xml.rels"] = rels([
        rel("rS1", "worksheet", "worksheets/sheet1.xml"),
        rel("rS2", "worksheet", "worksheets/sheet2.xml"),
        rel("rS3", "worksheet", "worksheets/sheet3.xml"),
        rel("rS4", "worksheet", "worksheets/sheet4.xml"),
        rel("rSt", "styles", "styles.xml"),
    ])
    parts["xl/styles.xml"] = f'<styleSheet xmlns="{MAIN}"><cellXfs count="1"><xf numFmtId="0"/></cellXfs></styleSheet>'

    fa_rows = [f'<row r="1">{inline("A1", "FactID")}{inline("B1", "CatCode")}{inline("C1", "CatName")}{inline("D1", "AmountTxt")}{inline("E1", "RegionGrp")}</row>']
    sample_a = [
        ("F-01", "C1", "Motor", "100.25", "NORTH"),
        ("F-02", "C1", "Motor", "200.50", "SOUTH"),
        ("F-03", "C2", "Property", "50.00", "NORTH"),
        ("F-04", "C2", "Property", "75.25", "SOUTH"),
    ]
    for r, row in enumerate(sample_a, 2):
        fa_rows.append(f'<row r="{r}">{inline(f"A{r}", row[0])}{inline(f"B{r}", row[1])}{inline(f"C{r}", row[2])}<c r="D{r}"><v>{row[3]}</v></c>{inline(f"E{r}", row[4])}</row>')
    parts["xl/worksheets/sheet1.xml"] = f'<worksheet xmlns="{MAIN}"><sheetData>{"".join(fa_rows)}</sheetData></worksheet>'

    fb_rows = [f'<row r="1">{inline("A1", "FactID")}{inline("B1", "CatCode")}{inline("C1", "CatName")}{inline("D1", "AmountTxt")}{inline("E1", "RegionGrp")}</row>']
    fb_rows.append(f'<row r="2">{inline("A2", "F-05")}{inline("B2", "C1")}{inline("C2", "Motor")}<c r="D2"><v>30.00</v></c>{inline("E2", "NORTH")}</row>')
    parts["xl/worksheets/sheet2.xml"] = f'<worksheet xmlns="{MAIN}"><sheetData>{"".join(fb_rows)}</sheetData></worksheet>'

    dim_rows = [
        f'<row r="1">{inline("A1", "CatCode")}{inline("B1", "CatLabel")}</row>',
        f'<row r="2">{inline("A2", "C1")}{inline("B2", "Motor Insurance")}</row>',
        f'<row r="3">{inline("A3", "C2")}{inline("B3", "Property Insurance")}</row>',
    ]
    parts["xl/worksheets/sheet3.xml"] = f'<worksheet xmlns="{MAIN}"><sheetData>{"".join(dim_rows)}</sheetData></worksheet>'

    wide_rows = [
        f'<row r="1">{inline("A1", "LineID")}{inline("B1", "Jan")}{inline("C1", "Feb")}{inline("D1", "Mar")}</row>',
        f'<row r="2">{inline("A2", "L1")}<c r="B2"><v>10.10</v></c><c r="C2"><v>20.20</v></c><c r="D2"><v>30.30</v></c></row>',
        f'<row r="3">{inline("A3", "L2")}<c r="B3"><v>40.40</v></c><c r="C3"><v>50.50</v></c><c r="D3"><v>60.60</v></c></row>',
    ]
    parts["xl/worksheets/sheet4.xml"] = f'<worksheet xmlns="{MAIN}"><sheetData>{"".join(wide_rows)}</sheetData></worksheet>'

    parts["[Content_Types].xml"] = (
        f'<Types xmlns="{CT}">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        f'<Override PartName="/xl/workbook.xml" ContentType="{MIME}sheet.main+xml"/>'
        f'<Override PartName="/xl/styles.xml" ContentType="{MIME}styles+xml"/>'
        f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{MIME}worksheet+xml"/>'
        f'<Override PartName="/xl/worksheets/sheet2.xml" ContentType="{MIME}worksheet+xml"/>'
        f'<Override PartName="/xl/worksheets/sheet3.xml" ContentType="{MIME}worksheet+xml"/>'
        f'<Override PartName="/xl/worksheets/sheet4.xml" ContentType="{MIME}worksheet+xml"/>'
        '</Types>'
    )
    with path.open("xb") as raw, ZipFile(raw, "w", compression=ZIP_DEFLATED) as zf:
        for k, v in parts.items():
            zf.writestr(info(k), v.encode("utf-8"))


class R02PlanV2AndFixturesTests(unittest.TestCase):
    def test_plan_v2_all_nine_operations_and_optional_sqlite(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            wb = root / "dag_wb.xlsx"
            _write_dag_test_workbook(wb)
            rc_a, res, _, err_a = _run_arch(wb, root / "arch", internal=True)
            self.assertEqual(rc_a, 0, msg=str(err_a))
            sha = _sha256(wb)
            regs = {res.aliases.get(r.sheet, r.sheet): r.alias for r in res.regions if r.rows > 0}
            r_fa, r_fb, r_dim, r_wide = regs["FactsA"], regs["FactsB"], regs["DimCat"], regs["MonthlyWide"]

            plan = {
                "schema": 2,
                "source_sha256": sha,
                "report_policy": "internal",
                "model_style": "conservative_relational",
                "approved": True,
                "regions": [r.geometry() for r in res.regions if r.resolved and r.rows],
                "internal_names": res.aliases,
                "steps": [
                    {"step_id": "s_ren", "op": "rename", "regions": [r_fa], "depends_on": [], "output_name": "facts_renamed", "renames": {"C001": "fact_id", "C002": "cat_code", "C003": "cat_name", "C004": "amount_txt", "C005": "region_grp"}, "approved": True, "lossy": False},
                    {"step_id": "s_reo", "op": "reorder", "regions": [r_fa], "depends_on": ["s_ren"], "input_table": "facts_renamed", "output_name": "facts_reordered", "columns": ["fact_id", "cat_code", "cat_name", "region_grp", "amount_txt"], "approved": True, "lossy": False},
                    {"step_id": "s_cast", "op": "safe_cast", "regions": [r_fa], "depends_on": ["s_reo"], "input_table": "facts_reordered", "output_name": "facts_typed", "casts": {"amount_txt": "DECIMAL(38,10)"}, "approved": True, "lossy": False},
                    {"step_id": "s_split", "op": "split", "regions": [r_fa], "depends_on": ["s_cast"], "input_table": "facts_typed", "output_name": "facts_split", "where_col": "region_grp", "where_values": ["NORTH"], "approved": True, "lossy": False},
                    {"step_id": "s_app", "op": "append", "regions": [r_fa, r_fb], "depends_on": [], "output_name": "facts_combined", "approved": True, "lossy": False},
                    {"step_id": "s_pk", "op": "validate_key", "regions": [r_dim], "depends_on": [], "output_name": "dim_pk_check", "columns": ["CatCode"], "approved": True, "lossy": False},
                    {"step_id": "s_fk", "op": "validate_fk", "regions": [r_fa, r_dim], "depends_on": ["s_pk"], "output_name": "facts_dim_fk", "source_columns": ["CatCode"], "target_columns": ["CatCode"], "approved": True, "lossy": False},
                    {"step_id": "s_dec", "op": "decompose", "regions": [r_fa], "depends_on": ["s_cast"], "input_table": "facts_typed", "output_name": "facts_norm", "columns": ["cat_code", "cat_name"], "approved": True, "lossy": False},
                    {"step_id": "s_unp", "op": "unpivot", "regions": [r_wide], "depends_on": [], "output_name": "monthly_long", "id_columns": ["C001"], "value_columns": ["C002", "C003", "C004"], "period_labels": ["Jan", "Feb", "Mar"], "key_column_name": "month_name", "value_column_name": "metric_value", "approved": True, "lossy": False},
                ],
            }
            plan_path = root / "plan_v2.json"
            plan_path.write_text(json.dumps(plan, indent=2), encoding="utf-8")

            # Export WITH optional SQLite disabled by default
            rc1, _, tgt1, err1 = _run_export(wb, root / "ex1", internal=True, duckdb_flag=True, model_sqlite=False, plan_path=plan_path)
            self.assertEqual(rc1, 0, msg=str(err1))
            self.assertTrue((tgt1 / "model" / "data_model.duckdb").is_file())
            self.assertFalse((tgt1 / "model" / "data_model.sqlite").exists())

            # Export WITH --model-sqlite enabled
            rc2, _, tgt2, err2 = _run_export(wb, root / "ex2", internal=True, duckdb_flag=True, model_sqlite=True, plan_path=plan_path)
            self.assertEqual(rc2, 0, msg=str(err2))
            self.assertTrue((tgt2 / "model" / "data_model.sqlite").is_file())

            for fname in ("schema.sql", "data_dictionary.json", "transformation_lineage.json", "model_validation.json"):
                self.assertTrue((tgt2 / "model" / fname).is_file(), f"Missing model/{fname}")
            for fname in ("as_is_erd.svg", "to_be_erd.svg", "erd.mmd"):
                self.assertTrue((tgt2 / "documentation" / fname).is_file(), f"Missing documentation/{fname}")
            val = json.loads((tgt2 / "model" / "model_validation.json").read_text(encoding="utf-8"))
            dec_rec = next(v for v in val["checks"] if v["op"] == "decompose")
            self.assertTrue(dec_rec["bag_semantics_lossless"])

            con = duckdb.connect(str(tgt2 / "model" / "data_model.duckdb"), read_only=True)
            unp_sum = Decimal(str(con.execute("SELECT SUM(CAST(metric_value AS DECIMAL(38,10))) FROM monthly_long").fetchone()[0]))
            con.close()
            self.assertEqual(unp_sum, Decimal("212.10"))

            scon = sqlite3.connect(str(tgt2 / "model" / "data_model.sqlite"))
            tbls = {r[0] for r in scon.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            scon.close()
            self.assertIn("facts_norm_base", tbls)
            self.assertIn("facts_norm_dim", tbls)
            self.assertIn("monthly_long", tbls)

    def test_plan_v2_rejects_cycles_sql_conflicts_stale_hash_lossy_and_bad_fd(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            wb = root / "dag_wb.xlsx"
            _write_dag_test_workbook(wb)
            rc_a, res, _, err_a = _run_arch(wb, root / "arch", internal=True)
            self.assertEqual(rc_a, 0, msg=str(err_a))
            sha = _sha256(wb)
            r_fa = next(r.alias for r in res.regions if res.aliases.get(r.sheet) == "FactsA" and r.rows > 0)

            def _write_plan(name: str, steps: list[dict], *, mod_sha: str | None = None) -> Path:
                p = root / name
                p.write_text(
                    json.dumps({
                        "schema": 2,
                        "source_sha256": mod_sha or sha,
                        "report_policy": "internal",
                        "model_style": "conservative_relational",
                        "approved": True,
                        "regions": [r.geometry() for r in res.regions if r.resolved and r.rows],
                        "internal_names": res.aliases,
                        "steps": steps,
                    }),
                    encoding="utf-8",
                )
                return p

            # 1. Cycle in depends_on
            p_cyc = _write_plan("cyc.json", [
                {"step_id": "a", "op": "rename", "regions": [r_fa], "depends_on": ["b"], "output_name": "t1", "renames": {"C001": "k"}, "approved": True},
                {"step_id": "b", "op": "reorder", "regions": [r_fa], "depends_on": ["a"], "output_name": "t2", "columns": ["C001", "C002", "C003", "C004", "C005"], "approved": True},
            ])
            rc1, _, _, err1 = _run_export(wb, root / "o1", internal=True, plan_path=p_cyc)
            self.assertNotEqual(rc1, 0)
            self.assertEqual(err1.code, "invalid_plan_operation")

            # 2. Embedded SQL injection key
            p_sql = _write_plan("sql.json", [
                {"step_id": "a", "op": "rename", "regions": [r_fa], "depends_on": [], "output_name": "t1", "sql": "DROP TABLE x", "approved": True},
            ])
            rc2, _, _, err2 = _run_export(wb, root / "o2", internal=True, plan_path=p_sql)
            self.assertNotEqual(rc2, 0)
            self.assertEqual(err2.code, "invalid_plan_operation")

            # 3. Unchained concurrent rename + reorder conflict on same region
            p_conf = _write_plan("conf.json", [
                {"step_id": "a", "op": "rename", "regions": [r_fa], "depends_on": [], "output_name": "t1", "renames": {"C001": "k"}, "approved": True},
                {"step_id": "b", "op": "reorder", "regions": [r_fa], "depends_on": [], "output_name": "t2", "columns": ["C001", "C002", "C003", "C004", "C005"], "approved": True},
            ])
            rc3, _, _, err3 = _run_export(wb, root / "o3", internal=True, plan_path=p_conf)
            self.assertNotEqual(rc3, 0)
            self.assertEqual(err3.code, "conflicting_operations")

            # 4. Lossy without lossy_approved=True
            p_loss = _write_plan("loss.json", [
                {"step_id": "a", "op": "safe_cast", "regions": [r_fa], "depends_on": [], "output_name": "t1", "casts": {"AmountTxt": "INTEGER"}, "approved": True, "lossy": True},
            ])
            rc4, _, _, err4 = _run_export(wb, root / "o4", internal=True, plan_path=p_loss)
            self.assertNotEqual(rc4, 0)
            self.assertEqual(err4.code, "plan_approval")

            # 5. Stale SHA
            p_stale = _write_plan("stale.json", [
                {"step_id": "a", "op": "rename", "regions": [r_fa], "depends_on": [], "output_name": "t1", "renames": {"C001": "k"}, "approved": True},
            ], mod_sha="f" * 64)
            rc5, _, _, err5 = _run_export(wb, root / "o5", internal=True, plan_path=p_stale)
            self.assertNotEqual(rc5, 0)
            self.assertEqual(err5.code, "stale_plan")

            # 6. Decompose on Fixture B violating FD (Branch_ID -> Branch_Region has conflict!) fails closed
            wb_b = root / "fb.xlsx"
            write_fixture_b_large_relational(wb_b, n_fact=300, n_customers=30, n_products=20)
            rc_b, res_b, _, err_b = _run_arch(wb_b, root / "arch_b", internal=True)
            self.assertEqual(rc_b, 0, msg=str(err_b))
            txn_b = next(r.alias for r in res_b.regions if res_b.aliases.get(r.sheet) == "Transactions")
            p_bad_fd = root / "bad_fd.json"
            p_bad_fd.write_text(json.dumps({
                "schema": 2,
                "source_sha256": _sha256(wb_b),
                "report_policy": "internal",
                "model_style": "conservative_relational",
                "approved": True,
                "regions": [r.geometry() for r in res_b.regions if r.resolved and r.rows],
                "internal_names": res_b.aliases,
                "steps": [{
                    "step_id": "bad_dec",
                    "op": "decompose",
                    "regions": [txn_b],
                    "depends_on": [],
                    "output_name": "bad_norm",
                    "columns": ["C007", "C008"],
                    "approved": True,
                    "lossy": False,
                }],
            }), encoding="utf-8")
            rc6, _, _, err6 = _run_export(wb_b, root / "out_bad_fd", internal=True, duckdb_flag=True, plan_path=p_bad_fd)
            self.assertNotEqual(rc6, 0)
            self.assertEqual(err6.code, "lossless_join")

    def test_fixture_c_end_to_end_export_preserves_sql_formula_strings_and_exact_decimals(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            wb = root / "fixture_c.xlsx"
            write_fixture_c_adversarial(wb)
            # Fixture C has restricted/hidden/protected sheets, hidden rows, hidden cols -> export MUST fail closed with incomplete_export
            rc_inc, _, _, err_inc = _run_export(
                wb, root / "out_c_inc", internal=False, duckdb_flag=True, allow_visible_sst=True, allow_formula_data=True
            )
            self.assertNotEqual(rc_inc, 0)
            self.assertEqual(err_inc.code, "incomplete_export")

            # Clean unhidden workbook carrying identical adversarial strings (=cmd| formula text, SQLi, 22-digit exact Decimal)
            # must preserve all strings and precision verbatim in SQLite and DuckDB without execution!
            wb_lit = root / "lit_adv.xlsx"
            parts = {
                "_rels/.rels": rels([rel("rWb", "officeDocument", "xl/workbook.xml")]),
                "xl/workbook.xml": f'<workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets><sheet name="CleanAdv" sheetId="1" r:id="rS1"/></sheets></workbook>',
                "xl/_rels/workbook.xml.rels": rels([rel("rS1", "worksheet", "worksheets/sheet1.xml"), rel("rSt", "styles", "styles.xml")]),
                "xl/styles.xml": f'<styleSheet xmlns="{MAIN}"><cellXfs count="1"><xf numFmtId="0"/></cellXfs></styleSheet>',
                "xl/worksheets/sheet1.xml": (
                    f'<worksheet xmlns="{MAIN}"><sheetData>'
                    f'<row r="1">{inline("A1", "Row_ID")}{inline("B1", "Payload_Text")}{inline("C1", "Amount_USD")}</row>'
                    f'<row r="2">{inline("A2", "R01")}{inline("B2", "\'; DROP TABLE extracted; --")}<c r="C2"><v>0012.1250000000000000012300</v></c></row>'
                    f'<row r="3">{inline("A3", "R02")}{inline("B3", "=cmd|\' /C calc\'!A0")}<c r="C3"><v>99.5000</v></c></row>'
                    f'</sheetData></worksheet>'
                ),
                "[Content_Types].xml": (
                    f'<Types xmlns="{CT}"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                    f'<Override PartName="/xl/workbook.xml" ContentType="{MIME}sheet.main+xml"/>'
                    f'<Override PartName="/xl/styles.xml" ContentType="{MIME}styles+xml"/>'
                    f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{MIME}worksheet+xml"/></Types>'
                ),
            }
            with wb_lit.open("xb") as raw, ZipFile(raw, "w", compression=ZIP_DEFLATED) as zf:
                for k, v in parts.items():
                    zf.writestr(info(k), v.encode("utf-8"))

            rc, _, tgt, err = _run_export(wb_lit, root / "out_lit", internal=True, duckdb_flag=True)
            self.assertEqual(rc, 0, msg=str(err))
            scon = sqlite3.connect(str(tgt / "extracted" / "tables.sqlite"))
            rows = [json.loads(r[0]) for r in scon.execute('SELECT cells FROM "S001_T001" ORDER BY source_row').fetchall()]
            scon.close()
            self.assertEqual(rows[0][1][2], "'; DROP TABLE extracted; --")
            self.assertEqual(rows[0][2][4], "0012.1250000000000000012300")
            self.assertEqual(rows[1][1][2], "=cmd|' /C calc'!A0")


if __name__ == "__main__":
    unittest.main()
