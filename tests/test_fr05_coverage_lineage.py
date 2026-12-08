"""Independent coverage reconciliation and lineage tests for FR05 and FR10."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import json
import sqlite3

from examples.generate_samples import write_architecture_sample
from src.intelligence import concept, conflict, currency_suffix, domain_concept, tokens
from src.models import Limits, Policy
from src.analyzer import analyze
from test_cli import call


class FR05CoverageAndFR10TerminologyTests(TestCase):
    def test_exact_non_overlapping_coverage_on_architecture_fixture(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            src_path = root / "Sentetik Mimari.xlsx"
            out_dir = root / "out"
            out_dir.mkdir()
            write_architecture_sample(src_path)

            with src_path.open("rb") as stream:
                result = analyze(stream, Policy("architecture"), Limits())

            # Independent fixture expectations: 6 sheets, 8 regions, 136 body rows
            self.assertEqual(len(result.regions), 8)
            self.assertEqual(sum(r.rows for r in result.regions), 136)

            cov = result.coverage
            buckets = (
                cov["resolved_region_header_cells"]
                + cov["resolved_region_body_cells"]
                + cov["excluded_subtotal_footer_cells"]
                + cov["unresolved_region_cells"]
                + cov["standalone_formula_cells"]
                + cov["other_non_tabular_cells"]
            )
            self.assertEqual(buckets, cov["total_scanned_cells"])
            self.assertEqual(cov["resolved_region_header_cells"], 26)
            self.assertEqual(cov["resolved_region_body_cells"], 432)
            self.assertEqual(cov["excluded_subtotal_footer_cells"], 2)
            self.assertEqual(cov["unresolved_region_cells"], 0)
            self.assertEqual(cov["standalone_formula_cells"], 7)
            self.assertEqual(cov["other_non_tabular_cells"], 0)
            self.assertEqual(cov["total_scanned_cells"], 467)
            self.assertEqual(cov["absent_body_positions"], 16)
            self.assertIn("S004/R53C1:C2", cov["footer_coords"])
            self.assertEqual(len(cov["standalone_formula_coords"]), 7)
            self.assertTrue(all(c.startswith("S006/R") for c in cov["standalone_formula_coords"]))

            # Selected-region subset export records selected vs unselected coverage separately
            status, _, err = call([
                str(src_path), "--mode", "export", "--allow-data-export",
                "--region", "S001/T001", "--output", str(out_dir),
            ])
            self.assertEqual(status, 3, err)
            stage = next(out_dir.glob("ExcelLens-*"))
            val = json.loads((stage / "documentation/validation.json").read_text(encoding="utf-8"))
            self.assertTrue(val["selected_region_pass_is_not_full_workbook_reconstruction"])
            self.assertEqual(val["coverage"]["selected_region_extraction_coverage"], "selected_regions_subset")
            self.assertEqual(val["coverage"]["exported_region_body_cells"], 144)
            self.assertEqual(val["coverage"]["unselected_region_body_cells"], 432 - 144)

    def test_domain_concepts_currency_and_ranking(self):
        # Preserve negative gate in concept() while classifying bounded domain concepts separately
        self.assertIsNone(concept("Net Earned Premium"))
        self.assertEqual(domain_concept("Net Earned Premium EUR"), "Net_Earned_Premium")
        self.assertEqual(domain_concept("Net Kazanılmış Prim TRY"), "Net_Earned_Premium")
        self.assertEqual(domain_concept("Gross Written Premium"), "GWP")
        self.assertEqual(domain_concept("Paid Claims USD"), "Paid_Claims")
        self.assertEqual(domain_concept("Incurred Claims USD"), "Incurred_Claims")
        self.assertEqual(currency_suffix("Net Earned Premium EUR"), "EUR")
        self.assertTrue(conflict(tokens("Actual Revenue"), tokens("Budget Revenue")))
        self.assertTrue(conflict(tokens("Budget Variance"), tokens("Actual Amount")))
        self.assertTrue(conflict(tokens("Premium EUR"), tokens("Premium USD")))

        with TemporaryDirectory(dir=Path.cwd()) as d:
            src_path = Path(d) / "arch.xlsx"
            write_architecture_sample(src_path)
            with src_path.open("rb") as stream:
                result = analyze(stream, Policy("architecture"), Limits())

            kpis = {(m.scope, m.label): m for m in result.rows["KPI Candidates"]}
            self.assertIn(("S004/T004/C001", "Net_Earned_Premium"), kpis)
            self.assertIn("currency=EUR", kpis[("S004/T004/C001", "Net_Earned_Premium")].note)

            # Substantive operations (decompose/append) ranked before reorder/rename
            ops = [op["op"] for op in result.proposals]
            first_cosmetic = min(i for i, op in enumerate(ops) if op in ("reorder", "rename"))
            last_substantive = max(i for i, op in enumerate(ops) if op in ("decompose", "append"))
            self.assertLess(last_substantive, first_cosmetic)
