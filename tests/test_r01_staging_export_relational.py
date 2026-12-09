"""R01 adversarial tests: >100k relational oracles, V2 parity, fastexcel gating, staging, and export."""
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
import zipfile

import polars as pl

from examples.generate_samples import write_architecture_sample, write_sample
from src.analyzer import analyze
from src.capabilities import CapabilityState
from src.contracts import AuthorizationScope, CancellationToken
from src.models import Limits, Policy
from src.security import AuditError
from src.v2 import fast_reader_available
from src.v2.duckdb_engine import DuckDBEngine
from src.v2.exporter import extract_v2
from src.v2.fast_reader import ExperimentalCalamineAdapter
from src.v2.ingest import IngestionCounters, scan_worksheet_single_pass
from src.v2.relational import ExactRelationalVerifier
from src.v2.staging import BoundedStagingContext, StagingConfig


def _build_fidelity_xlsx(path: Path) -> None:
    """Create a workbook exercising leading zeros, >15-digit decimals, empty string vs null/blank, 1904 dates."""
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
        '<Override PartName="/xl/tables/table1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.table+xml"/>'
        '</Types>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )
    wb = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Ledger" sheetId="1" r:id="rId1"/></sheets>'
        '</workbook>'
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
        '</Relationships>'
    )
    styles = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<numFmts count="1"><numFmt numFmtId="164" formatCode="0.0000"/></numFmts>'
        '<cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="164"/></cellXfs>'
        '</styleSheet>'
    )
    sst = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="7" uniqueCount="7">'
        '<si><t>AccountCode</t></si>'
        '<si><t>Amount</t></si>'
        '<si><t>Note</t></si>'
        '<si><t>00123</t></si>'
        '<si><t></t></si>'
        '<si><t>00999</t></si>'
        '<si><t>clean</t></si>'
        '</sst>'
    )
    rows_xml = [
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1" t="s"><v>2</v></c></row>',
        '<row r="2"><c r="A2" t="s"><v>3</v></c><c r="B2" s="1"><v>0012.1250000000000000012300</v></c><c r="C2" t="s"><v>4</v></c></row>',
        # Row 3 physically missing (row_present=0)
        '<row r="4"><c r="A4" t="s"><v>5</v></c><c r="B4" s="1"><v>100.0000</v></c><c r="C4" t="inlineStr"><is><t/></is></c></row>',
    ]
    # Add 10 more clean rows so min_group=10 thresholds are satisfied
    for r in range(5, 16):
        rows_xml.append(
            f'<row r="{r}"><c r="A{r}" t="s"><v>5</v></c><c r="B{r}" s="1"><v>{r}.2500</v></c><c r="C{r}" t="s"><v>6</v></c></row>'
        )
    sheet = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheetData>{"".join(rows_xml)}</sheetData>'
        '<tableParts count="1"><tablePart r:id="rIdT1"/></tableParts>'
        '</worksheet>'
    )
    sheet_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rIdT1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/table" Target="../tables/table1.xml"/>'
        '</Relationships>'
    )
    table_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<table xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'id="1" name="LedgerTable" displayName="LedgerTable" ref="A1:C15" headerRowCount="1" totalsRowCount="0">'
        '<tableColumns count="3">'
        '<tableColumn id="1" name="AccountCode"/>'
        '<tableColumn id="2" name="Amount"/>'
        '<tableColumn id="3" name="Note"/>'
        '</tableColumns>'
        '</table>'
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", wb)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        zf.writestr("xl/styles.xml", styles)
        zf.writestr("xl/sharedStrings.xml", sst)
        zf.writestr("xl/tables/table1.xml", table_xml)
        zf.writestr("xl/worksheets/_rels/sheet1.xml.rels", sheet_rels)
        zf.writestr("xl/worksheets/sheet1.xml", sheet)


class R01StagingExportRelationalTests(TestCase):
    def test_exact_relational_verifier_over_100k_rows(self):
        n_fact = 120_000
        n_dim = 5_000
        dim_df = pl.DataFrame({
            "acct_id": [f"ACC-{i:05d}" for i in range(n_dim)],
            "acct_type": ["asset" if i % 2 == 0 else "liability" for i in range(n_dim)],
        })
        # Inject 2 orphan keys (-1) and repeated keys in fact table + perfect FD (acct_id -> acct_type_copy)
        fact_df = pl.DataFrame({
            "fact_id": list(range(1, n_fact + 1)),
            "acct_id": [f"ACC-{i % n_dim:05d}" if i < n_fact - 2 else f"ORPHAN-{i}" for i in range(n_fact)],
            "tenant_id": [i % 10 for i in range(n_fact)],
            "line_seq": [i // 10 for i in range(n_fact)],
            "grp": [f"G-{i % 50:02d}" for i in range(n_fact)],
            "grp_label": [f"Label-{i % 50:02d}" for i in range(n_fact)],
        })
        with DuckDBEngine(":memory:", threads=4) as eng:
            eng.create_table_from_polars("dim_acct", dim_df)
            eng.create_table_from_polars("fact_gl", fact_df)
            rel = ExactRelationalVerifier(eng)

            pk = rel.verify_single_key("fact_gl", "fact_id", "S001/T001")
            self.assertEqual(pk.capability, CapabilityState.VERIFIED)
            self.assertEqual(pk.row_count, n_fact)

            non_pk = rel.verify_single_key("fact_gl", "acct_id", "S001/T001")
            self.assertEqual(non_pk.capability, CapabilityState.FAILED)

            comp_pk = rel.verify_composite_key("fact_gl", ["tenant_id", "line_seq"], "S001/T001")
            self.assertEqual(comp_pk.capability, CapabilityState.VERIFIED)

            fk = rel.verify_inclusion("fact_gl", "acct_id", "dim_acct", "acct_id", "S001/T001", "S002/T001")
            self.assertEqual(fk.capability, CapabilityState.VERIFIED)
            self.assertEqual(fk.unmatched_count, 2)
            self.assertEqual(fk.multiplicity, "many_to_one")

            fd_ok = rel.verify_functional_dependency("fact_gl", ["grp"], "grp_label", "S001/T001")
            self.assertEqual(fd_ok.violation_groups, 0)
            self.assertEqual(fd_ok.violation_rows, 0)

            fd_bad = rel.verify_functional_dependency("fact_gl", ["grp"], "acct_id", "S001/T001")
            self.assertGreater(fd_bad.violation_groups, 0)

    def test_v2_vs_legacy_fidelity_parity_and_duckdb_parquet_export(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            src = root / "fidelity.xlsx"
            _build_fidelity_xlsx(src)

            with src.open("rb") as f:
                res_leg = analyze(f, Policy("architecture", engine="legacy"), Limits())
            with src.open("rb") as f:
                res_v2 = analyze(f, Policy("architecture", engine="v2"), Limits())

            def semantic_rows(res):
                return [
                    (sec, m.scope, m.label, m.value, m.state)
                    for sec in res.sections
                    for m in res.rows.get(sec, ())
                    if not (sec == "Audit Limits" and m.label in ("read_bytes", "xml_nodes"))
                ]

            self.assertEqual(semantic_rows(res_leg), semantic_rows(res_v2))
            leg_bytes = next(m.value for m in res_leg.rows["Audit Limits"] if m.label == "read_bytes")
            v2_bytes = next(m.value for m in res_v2.rows["Audit Limits"] if m.label == "read_bytes")
            self.assertLess(v2_bytes, leg_bytes)

            stage = root / "stage_v2"
            stage.mkdir()
            with src.open("rb") as f:
                from src.security import digest
                src_hash = digest(f, Limits().archive_bytes).hex()
                f.seek(0)
                extract_v2(
                    stage, f, Policy("export", engine="v2"), Limits(), res_v2, src_hash, [], None, False,
                    analytical_sql=True, export_duckdb=True, export_parquet=True, threads=2, memory_limit_mb=256,
                )

            # Check physical row 3 absent, leading zeros preserved, >15-digit Decimal exact, "" vs None distinct
            db_canon = sqlite3.connect(stage / "extracted" / "tables.sqlite")
            try:
                rows = {r: (present, json.loads(pay)) for r, present, pay in db_canon.execute(
                    "SELECT source_row, row_present, cells FROM s001_t001 ORDER BY source_row"
                )}
                self.assertEqual(rows[2][0], 1)
                self.assertEqual(rows[2][1][0][2], "00123")
                self.assertEqual(rows[2][1][1][2], "0012.1250000000000000012300")
                self.assertEqual(rows[2][1][2][2], "")
                self.assertEqual(rows[3], (0, []))
                self.assertEqual(rows[4][1][2][2], "")
            finally:
                db_canon.close()

            # Check DuckDB & Parquet outputs match exact Decimal/VARCHAR preservation
            val = json.loads((stage / "documentation" / "validation.json").read_text(encoding="utf-8"))
            self.assertEqual(val["status"], "verified")
            self.assertEqual(val["duckdb_export"]["status"], "verified")
            self.assertEqual(len(val["duckdb_export"]["parquet_files"]), 1)
            pq_file = stage / val["duckdb_export"]["parquet_files"][0]
            self.assertTrue(pq_file.is_file())
            df_pq = pl.read_parquet(pq_file)
            row2 = df_pq.filter(pl.col("_source_row") == 2).to_dicts()[0]
            self.assertEqual(row2["account_code"], "00123")
            self.assertEqual(row2["amount"], "0012.1250000000000000012300")
            self.assertEqual(row2["note"], "")
            row3 = df_pq.filter(pl.col("_source_row") == 3).to_dicts()[0]
            self.assertEqual(row3["_row_present"], 0)
            self.assertIsNone(row3["account_code"])

    def test_fastexcel_refusal_on_restricted_and_fidelity_drift_detection(self):
        adapter = ExperimentalCalamineAdapter()
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            restricted = root / "restricted.xlsm"
            write_sample(restricted, restricted=True, extras=True)
            ok, compliance_state, _ = adapter.check_policy_compliance(restricted, Limits())
            self.assertFalse(ok)
            self.assertEqual(compliance_state, CapabilityState.RESTRICTED.value)

            clean = root / "arch.xlsx"
            write_architecture_sample(clean)
            if fast_reader_available():
                res_restricted = adapter.read_experimental(restricted, Limits())
                self.assertEqual(res_restricted["status"], CapabilityState.RESTRICTED.value)
                cmp = adapter.compare_with_secure_reader(clean, Limits())
                self.assertEqual(cmp["experimental_status"], CapabilityState.INFERRED.value)
                # arch.xlsx contains >15-digit decimals / error values / uncached formulas -> drift warnings recorded
                self.assertGreaterEqual(len(cmp["fidelity_findings"]), 1)
            else:
                res_unavail = adapter.read_experimental(clean, Limits())
                self.assertEqual(res_unavail["status"], CapabilityState.UNSUPPORTED.value)
                self.assertEqual(res_unavail["reason"], "fastexcel_not_installed")

    def test_bounded_staging_budget_refusal_and_temp_cleanup_on_failure(self):
        cfg_mem_only = StagingConfig(memory_budget_bytes=1024, allow_temp_storage=False)
        with BoundedStagingContext(cfg_mem_only) as ctx:
            self.assertTrue(ctx.track_memory(512))
            self.assertFalse(ctx.track_memory(1024))
            with self.assertRaises(AuditError):
                ctx.ensure_temp_dir()

        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            cfg_temp = StagingConfig(memory_budget_bytes=1024, allow_temp_storage=True, temp_root=root)
            leaked_dir = None
            with self.assertRaises(RuntimeError):
                with BoundedStagingContext(cfg_temp) as ctx:
                    leaked_dir = ctx.ensure_temp_dir()
                    (leaked_dir / "scratch.bin").write_bytes(b"1234")
                    raise RuntimeError("simulated mid-run failure")
            self.assertIsNotNone(leaked_dir)
            self.assertFalse(leaked_dir.exists())

    def test_source_tamper_fails_and_cleans_without_leaking(self):
        import main

        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            src = root / "arch.xlsx"
            out = root / "out"
            out.mkdir()
            write_architecture_sample(src)

            class _Settings:
                report_policy = "redacted"
                terminology = None
                allow_visible_shared_strings = False
                engine = "v2"
                memory_limit_mb = 256
                threads = 2
                emit_plan = False
                region = []
                plan = None
                allow_formula_data = True
                analytical_sql = False
                export_duckdb = True
                export_parquet = False
                resource_profile = "standard"

            def tamper_mid_run(stage_name):
                if stage_name == "reduce_profile_and_architecture":
                    with src.open("ab") as fh:
                        fh.write(b"\x00")

            with self.assertRaises(AuditError) as ctx:
                main.analyze_path(
                    src, out, "export", "html", "en", Limits(), False, _Settings(),
                    stage_hook=tamper_mid_run,
                )
            self.assertEqual(ctx.exception.code, "integrity")
            self.assertEqual(list(out.iterdir()), [])
