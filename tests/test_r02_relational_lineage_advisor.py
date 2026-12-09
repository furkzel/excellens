"""R02 tests for Two-Stage Exact DuckDB Discovery (120K+ rows), Lineage vs Relational keys, and Schema Advisor."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from examples.generate_r02_fixtures import (
    write_fixture_a_insurance,
    write_fixture_b_large_relational,
    write_fixture_c_adversarial,
)
from main import run_audit_for_gui


def _run_arch(wb: Path, out: Path, *, internal: bool = False, emit_plan: bool = False):
    out.mkdir(parents=True, exist_ok=True)
    argv = [str(wb), "--mode", "architecture", "--output", str(out), "--lang", "en", "--engine", "v2"]
    if internal:
        argv += ["--report-policy", "internal", "--allow-internal-names"]
    if emit_plan:
        argv.append("--emit-plan")
    return run_audit_for_gui(argv)


class R02RelationalLineageAdvisorTests(unittest.TestCase):
    def test_fixture_b_120k_exact_keys_composite_keys_orphans_and_fd_conflicts(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            wb = root / "fixture_b.xlsx"
            out = root / "out_b"
            write_fixture_b_large_relational(wb, n_fact=120_000, n_customers=5_000, n_products=500)

            # Exceeds Limits().relation_rows (50,000), forcing Stage 2 exact DuckDB full-row verification
            # Note: profiling on 120K rows hits DistinctBudget -> status 3 partial, while Stage 2 DuckDB still verifies exact keys/FKs!
            rc, res, _, err = _run_arch(wb, out, internal=True)
            self.assertIn(rc, (0, 3), msg=str(err))
            self.assertIsNotNone(res.relational_report)
            rr = res.relational_report
            self.assertEqual(rr["capability_state"], "verified")

            cust_a = next(r.alias for r in res.regions if res.aliases.get(r.sheet) == "Customers")
            prod_a = next(r.alias for r in res.regions if res.aliases.get(r.sheet) == "Products")
            txn_a = next(r.alias for r in res.regions if res.aliases.get(r.sheet) == "Transactions")

            # Single PKs: Customers.Customer_ID unique, Transactions.Txn_ID unique, Transactions.Dup_Business_ID rejected
            keys = {(k["region"], tuple(k["columns"])): k for k in rr["keys"]}
            self.assertTrue(keys[(cust_a, ("C001",))]["is_unique_key"])
            self.assertEqual(keys[(cust_a, ("C001",))]["row_count"], 5_000)
            self.assertTrue(keys[(txn_a, ("C001",))]["is_unique_key"])
            self.assertEqual(keys[(txn_a, ("C001",))]["row_count"], 120_000)
            self.assertFalse(keys[(txn_a, ("C006",))]["is_unique_key"])
            self.assertGreater(keys[(txn_a, ("C006",))]["duplicate_rows"], 0)

            # Composite PK: Products.(Category_ID, SKU_Code) == (C001, C002)
            ckeys = {(k["region"], tuple(k["columns"])): k for k in rr["composite_keys"]}
            self.assertTrue(ckeys[(prod_a, ("C001", "C002"))]["is_unique_key"])
            self.assertEqual(ckeys[(prod_a, ("C001", "C002"))]["row_count"], 500)

            # Single FKs: Valid_Customer_ID (C003) passes cleanly; Customer_ID (C002) fails with 5 orphans!
            fks = {
                (fk["source_region"], tuple(fk["source_columns"]), fk["target_region"], tuple(fk["target_columns"])): fk
                for fk in rr["foreign_keys"]
            }
            valid_fk = fks[(txn_a, ("C003",), cust_a, ("C001",))]
            self.assertTrue(valid_fk["valid_fk_candidate"])
            self.assertEqual(valid_fk["orphan_rows"], 0)

            orphan_fk = fks[(txn_a, ("C002",), cust_a, ("C001",))]
            self.assertFalse(orphan_fk["valid_fk_candidate"])
            self.assertEqual(orphan_fk["orphan_rows"], 5)

            # Composite FK: Transactions.(C004, C005) -> Products.(C001, C002) passes with 0 orphans!
            cfks = {
                (fk["source_region"], tuple(fk["source_columns"]), fk["target_region"], tuple(fk["target_columns"])): fk
                for fk in rr["composite_foreign_keys"]
            }
            comp_fk = cfks[(txn_a, ("C004", "C005"), prod_a, ("C001", "C002"))]
            self.assertTrue(comp_fk["valid_fk_candidate"])
            self.assertEqual(comp_fk["orphan_rows"], 0)

            # FD check: Branch_ID (C007) -> Branch_Region (C008) has an injected conflict on BR-00
            fds = {(fd["region"], tuple(fd["determinant"]), fd["dependent"]): fd for fd in rr["functional_dependencies"]}
            self.assertIn((txn_a, ("C007",), "C008"), fds)
            self.assertFalse(fds[(txn_a, ("C007",), "C008")]["holds_exact"])
            self.assertGreaterEqual(fds[(txn_a, ("C007",), "C008")]["violation_groups"], 1)

    def test_fixture_a_small_ref_table_lineage_advisor_svg_mermaid(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            wb = root / "fixture_a.xlsx"
            out = root / "out_a"
            write_fixture_a_insurance(wb)
            rc, res, target, err = _run_arch(wb, out, internal=True, emit_plan=True)
            self.assertIn(rc, (0, 3), msg=str(err))

            # Small 4-row RefStatusTable included in exact key/FK verification
            rr = res.relational_report
            self.assertIsNotNone(rr)
            ref_reg = next(r for r in res.regions if res.aliases.get(r.sheet) == "Products_Partners" and r.rows == 4)
            pol_reg = next(r for r in res.regions if res.aliases.get(r.sheet) == "Policy_Production" and r.rows == 40)
            fk_match = [
                fk for fk in rr["foreign_keys"]
                if fk["source_region"] == pol_reg.alias and fk["target_region"] == ref_reg.alias and fk["valid_fk_candidate"]
            ]
            self.assertTrue(fk_match)

            # Lineage distinguishes pivot, named range, structured ref, formula edges, and human-review recommendations
            lin = res.lineage
            self.assertIsNotNone(lin)
            self.assertTrue(lin.named_edges)
            self.assertTrue(lin.structured_edges)
            self.assertEqual(len(lin.pivot_source_edges), 2)
            self.assertTrue(lin.recommendations)
            for rec in lin.recommendations:
                self.assertTrue(rec.requires_human_review)
                self.assertFalse(rec.safe_to_delete)

            # Schema Advisor separates 5 model layers and renders SVG/Mermaid cleanly
            adv = res.schema_advice
            self.assertIsNotNone(adv)
            for layer in (
                "source_layout",
                "canonical_extracted_data",
                "proposed_relational_model",
                "verified_physical_model",
                "business_approved_model",
            ):
                self.assertIn(layer, adv.model_layers)
            self.assertIn(adv.model_style, ("conservative_relational", "star_schema_candidate"))
            self.assertTrue(adv.views)
            self.assertTrue(adv.indexes)
            self.assertIn("<svg", (target / "documentation" / "as_is_erd.svg").read_text(encoding="utf-8"))
            self.assertIn("<svg", (target / "documentation" / "to_be_erd.svg").read_text(encoding="utf-8"))
            self.assertIn("erDiagram", (target / "documentation" / "erd.mmd").read_text(encoding="utf-8"))

    def test_fixture_c_lineage_not_fully_reconstructable(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            wb = root / "fixture_c.xlsx"
            out = root / "out_c"
            write_fixture_c_adversarial(wb)
            rc, res, _, err = _run_arch(wb, out, internal=False)
            self.assertIn(rc, (0, 3), msg=str(err))
            self.assertIsNotNone(res.lineage)
            self.assertFalse(res.lineage.fully_reconstructable)
            self.assertTrue(res.lineage.reconstruction_blockers)


if __name__ == "__main__":
    unittest.main()
