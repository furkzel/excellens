from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from examples.generate_samples import write_sample
from src.explorer.admission import choose_first, progressive
from src.explorer.session import WorkbookSession
from src.security import AuditError


class ProgressiveTests(TestCase):
    def test_admission(self):
        parts = [("cover", 100), ("first", 40 << 20), ("second", 40 << 20)]
        self.assertEqual(choose_first(parts), "first")
        self.assertEqual(choose_first(parts, "cover"), "cover")
        self.assertTrue(progressive(parts, 8 << 30))
        self.assertFalse(progressive(parts[:2], 8 << 30))
        self.assertTrue(progressive(parts[:2], None))

    def staged(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "sample.xlsx"
        write_sample(path, restricted=True)
        with patch("src.explorer.admission.progressive", return_value=True):
            session = WorkbookSession(path, adaptive=True, priority_sheet="Other's Inputs")
        self.addCleanup(session.wait_disposed, 3)
        self.addCleanup(session.close)
        return session

    def test_promotion_and_protection(self):
        s = self.staged()
        first, active, hidden, locked = s.overview.sheets
        self.assertEqual(first.restriction_reason, "validation_pending")
        self.assertFalse(hidden.accessible)
        with self.assertRaises(AuditError):
            s.read_sheet_page(first)
        page = s.read_sheet_page(active)
        cancelled = Event()
        cancelled.set()
        with self.assertRaises(AuditError):
            s.complete_validation(cancelled)
        self.assertIs(s.overview.sheets[0], first)
        new = s.complete_validation()
        self.assertTrue(new.sheets[0].accessible)
        self.assertFalse(new.sheets[2].accessible)
        self.assertFalse(new.sheets[3].accessible)
        self.assertIs(page, s.read_sheet_page(active))
        self.assertTrue(s.read_sheet_page(new.sheets[0]).rows)
        self.assertIs(s.reader.strings, s._interactive_reader.strings)
        self.assertEqual(s.coverage_revision, 1)

    def test_mutation_blocks_promotion(self):
        s = self.staged()
        with s.path.open("ab") as f:
            f.write(b"x")
        with self.assertRaisesRegex(AuditError, "source_changed"):
            s.complete_validation()
        self.assertEqual(s.coverage_revision, 0)

    def test_prefix_anchor_and_region_reuse(self):
        s = self.staged()
        sh = s.complete_validation().sheets[0]
        page = s.read_sheet_page(sh, page_index=1, page_size=2)
        self.assertIn("A2-$B2", page.rows[0][5].formula)
        before = s._interactive_reader.package.read_bytes
        self.assertIs(page, s.read_sheet_page(sh, page_index=1, page_size=2))
        self.assertEqual(before, s._interactive_reader.package.read_bytes)
        region = s.collect_region_dataset(sh)
        after = s._analysis_reader.package.read_bytes
        self.assertIs(region, s.collect_region_dataset(sh))
        self.assertEqual(after, s._analysis_reader.package.read_bytes)

    def test_bounded_admission(self):
        from src.explorer.job_queue import Admission
        q = Admission(["page", "analytics", "relations", "primary"])
        q.submit(1, "primary", "open")
        q.submit(2, "relations", "search")
        q.submit(3, "analytics", "profile")
        q.submit(4, "page", "load_sheet_page")
        self.assertEqual(q.admit(), [4, 1, 2])
        self.assertEqual(q.submit(5, "analytics", "profile"), 3)
        self.assertFalse(q.admit())
        q.discard(2)
        self.assertEqual(q.admit(), [5])

    def test_join_parity(self):
        from src.explorer.join_counts import compare_counts
        left = {"s:001": 2, "n:1": 1, "s:1": 3}
        right = {"s:001": 4, "b:1": 1}
        f, r = compare_counts(left, right, 7, 6)
        self.assertEqual((f["estimated_join_rows"], f["unmatched_rows"], r["unmatched_rows"]), (8, 5, 2))
        self.assertEqual(f["cardinality"], "many_to_many")
        self.assertEqual(f["estimated_left_join_rows"], 13)
        self.assertEqual(compare_counts(right, left, 6, 7), (r, f))
        self.assertEqual(compare_counts({"n:1": 1}, {"s:1": 1}, 1, 1)[0]["cardinality"], "unmatched")

    def test_one_pending_sheet_only(self):
        s = self.staged()
        first, active, hidden, locked = s.overview.sheets
        page = s.read_sheet_page(active)
        promoted = s.complete_validation(requested=first.name)
        self.assertTrue(promoted.sheets[0].accessible)
        self.assertEqual(promoted.sheets[3].restriction_reason, "validation_pending")
        self.assertFalse(promoted.sheets[2].accessible)
        self.assertIs(page, s.read_sheet_page(active))
        completed = s.complete_validation(requested=locked.name)
        self.assertFalse(completed.sheets[3].accessible)
        self.assertNotEqual(completed.sheets[3].restriction_reason, "validation_pending")
        self.assertEqual(s.coverage_revision, 2)

    def test_order_cache_formula_mode(self):
        from src.explorer.working_view import _order_matches, _Spool
        from types import SimpleNamespace
        from io import BytesIO
        a = (1, 2, "filter", True, 50)
        b = (1, 2, "filter", False, 50)
        spool = object.__new__(_Spool)
        spool.offsets = {1: (0, 0)}
        spool.stream = BytesIO()
        spool.limit = 65536
        cache = a, (spool,)
        self.assertFalse(_order_matches(cache, b))
        spool.has_formulas = False
        self.assertTrue(_order_matches(cache, b))
        self.assertFalse(_order_matches(cache, (*b[:4], 51)))
        self.assertFalse(_order_matches((a, ({},)), b))
        spool[2] = {1: SimpleNamespace(col=1, display="", value=None, raw_value=None, formula="",
                                      has_cached_value=False, kind="formula", value_state="missing",
                                      style_id=0, number_format="")}
        self.assertFalse(_order_matches(cache, b))
        self.assertTrue(_order_matches(cache, a))
