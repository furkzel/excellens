"""FR04 approved transformation and lossless reconstruction tests."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import json
import sqlite3

from examples.generate_samples import write_architecture_sample
from src import exporter
from src.security import AuditError
from test_cli import call


class FR04TransformationTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.src = self.root / "Sentetik Mimari.xlsx"
        self.out = self.root / "out"
        self.out.mkdir()
        write_architecture_sample(self.src)

    def _emit_plan(self):
        status, _, err = call([str(self.src), "--mode", "architecture", "--emit-plan", "--output", str(self.out)])
        self.assertEqual(status, 3, err)
        plan_file = next(self.out.glob("ExcelLens-*/model_plan.json"))
        return json.loads(plan_file.read_text(encoding="utf-8"))

    def _write_plan(self, plan, name="plan.json"):
        p = self.root / name
        p.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
        return str(p)

    def test_decompose_full_row_and_value_reconciliation_with_analytical(self):
        before = sha256(self.src.read_bytes()).hexdigest()
        plan = self._emit_plan()
        plan["approved"] = True
        op = next(o for o in plan["operations"] if o["op"] == "decompose" and o["regions"] == ["S001/T001"])
        op["approved"] = True

        before_dirs = set(self.out.iterdir())
        status, _, err = call([
            str(self.src), "--mode", "export", "--allow-data-export",
            "--analytical-sql", "--plan", self._write_plan(plan), "--output", str(self.out),
        ])
        self.assertEqual(status, 3, err)
        self.assertEqual(sha256(self.src.read_bytes()).hexdigest(), before)
        stage = (set(self.out.iterdir()) - before_dirs).pop()

        with (closing(sqlite3.connect(stage / "extracted/tables.sqlite")) as src_db,
              closing(sqlite3.connect(stage / "model/data_model.sqlite")) as mod_db,
              closing(sqlite3.connect(stage / "analytics/analytical.sqlite")) as ana_db):
            orig = src_db.execute("SELECT source_row, row_present, cells FROM S001_T001 ORDER BY source_row").fetchall()
            rejoined = mod_db.execute(
                "SELECT source_row, row_present, cells, dependent FROM M_S001_T001_base "
                "JOIN M_S001_T001_dim USING(join_key) ORDER BY source_row"
            ).fetchall()
            self.assertEqual(len(orig), len(rejoined))
            for (r1, p1, c1), (r2, p2, c2, dep) in zip(orig, rejoined, strict=True):
                self.assertEqual((r1, p1), (r2, p2))
                restored = sorted([*json.loads(c2), json.loads(dep)], key=lambda x: x[0])
                self.assertEqual(json.loads(c1), restored)

            # Analytical views match source rows & multiplicity
            ana_base = ana_db.execute(
                'SELECT b."_source_row", b."product_id", d."product_category", b."amount", b."order_id" '
                'FROM "m_a_orders_table_base" b '
                'JOIN "m_a_orders_table_dim" d ON b."product_id" = d."product_id" '
                'ORDER BY b."_source_row"'
            ).fetchall()
            ana_orig = ana_db.execute(
                'SELECT "_source_row", "product_id", "product_category", "amount", "order_id" '
                'FROM "a_orders_table" ORDER BY "_source_row"'
            ).fetchall()
            self.assertEqual(ana_base, ana_orig)

    def test_decompose_rejects_value_fd_violation_across_styles(self):
        with closing(sqlite3.connect(":memory:")) as src, closing(sqlite3.connect(":memory:")) as tgt:
            src.execute("CREATE TABLE S001_T001 (source_row INTEGER, row_present INTEGER, cells TEXT)")
            # Same determinant value "K1" with different style IDs (0 vs 1) mapping to conflicting values "A" vs "B"
            c1 = [[1, "text", "K1", "s", "0", 0, 0, None, None, False, []],
                  [2, "text", "A", "s", "1", 0, 0, None, None, False, []]]
            c2 = [[1, "text", "K1", "s", "0", 1, 0, None, None, False, []],
                  [2, "text", "B", "s", "2", 0, 0, None, None, False, []]]
            src.execute("INSERT INTO S001_T001 VALUES (1, 1, ?)", (json.dumps(c1),))
            src.execute("INSERT INTO S001_T001 VALUES (2, 1, ?)", (json.dumps(c2),))
            with self.assertRaisesRegex(AuditError, "lossless_join"):
                exporter.decompose(src, tgt, "S001/T001", "M_S001_T001", 1, 2)

    def test_plan_tampering_duplicate_ops_and_region_bounds_rejected(self):
        plan = self._emit_plan()
        # Missing approval
        self.assertEqual(call([str(self.src), "--mode", "export", "--allow-data-export",
                               "--plan", self._write_plan(plan, "p0.json"), "--output", str(self.out)])[0], 2)
        # Duplicate operation entry
        dup = json.loads(json.dumps(plan))
        dup["approved"] = True
        dup["operations"].append(dict(dup["operations"][0], approved=True))
        self.assertEqual(call([str(self.src), "--mode", "export", "--allow-data-export",
                               "--plan", self._write_plan(dup, "p1.json"), "--output", str(self.out)])[0], 4)
        # Approved op on unselected --region
        sel = json.loads(json.dumps(plan))
        sel["approved"] = True
        next(o for o in sel["operations"] if o["op"] == "rename" and o["regions"] == ["S002/T001"])["approved"] = True
        self.assertEqual(call([str(self.src), "--mode", "export", "--allow-data-export",
                               "--region", "S001/T001", "--plan", self._write_plan(sel, "p2.json"),
                               "--output", str(self.out)])[0], 4)
