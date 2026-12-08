import unittest
from decimal import Decimal, localcontext

from src.formulas import shape, graph_stats
from src.models import AnalysisResult, Cell, Limits
from src.profiling import Column, DistinctBudget


def profile(values, limit=16, label="Amount"):
    limits = Limits(min_group=2, sample=limit, distinct=64)
    col = Column(label, limits, DistinctBudget(64))
    result = AnalysisResult("profile", limits)
    with localcontext() as ctx:
        ctx.prec = 50
        for row, value in enumerate(values, 1):
            if value is not None:
                kind, content = ("text", value) if isinstance(value, str) else ("number", Decimal(value))
                col.observe(Cell(row, 1, kind, content))
        col.report(result, "C001", len(values), False)
    return {m.label: m for m in result.rows["Data Profile"]}


class FormulaTests(unittest.TestCase):
    def test_quoted_sheet_absolute_and_relative_copy(self):
        result = shape("'O''Brien'!$A1+B$2", (1, 1), (2, 5))
        self.assertEqual([(r.sheet, r.first) for r in result.refs], [("O'Brien", (3, 1)), (None, (2, 7))])
        self.assertFalse(result.reasons)

    def test_strings_numbers_and_unknown_functions_are_not_references(self):
        result = shape('IF(TRUE,"A2""!B1",ELCANARY(A1)+1.2E10)', (1, 1))
        self.assertEqual([ref.first for ref in result.refs], [(1, 1)])
        self.assertEqual(result.functions, {"IF": 1, "other": 1})
        self.assertEqual(result.depth, 2)

    def test_dynamic_structured_external_bounds_and_full_refs(self):
        result = shape('SUM(A:A,$2:$4,Foo[Only],INDIRECT("Q2"),[1]Ext!A1,XFE1)', (1, 1))
        self.assertEqual([ref.kind for ref in result.refs], ["full_column", "full_row"])
        self.assertEqual(result.reasons, {"structured", "dynamic", "external", "ambiguous"})

    def test_unbalanced_syntax_rejects_edges(self):
        self.assertFalse(shape("SUM(A1", (1, 1)).refs)

    def test_relative_patterns_match_across_rows(self):
        a = shape("A2-B2", (2, 3))
        b = shape("A40-B40", (40, 3))
        self.assertEqual(a.signature, b.signature)

    def test_iterative_scc_and_dag(self):
        vertices = set(range(2500))
        chain = {(n, n+1) for n in range(2499)}
        self.assertEqual(graph_stats(vertices, chain)[3], 2499)
        _, _, cycles, path = graph_stats(vertices, chain | {(11, 10), (0, 0)})
        self.assertEqual({frozenset(m) for m in cycles}, {frozenset((10, 11)), frozenset((0,))})
        self.assertIsNone(path)


class ProfileTests(unittest.TestCase):
    def test_known_mean_variance_iqr_mad(self):
        values = profile([1, 2, 3, 4, 5])
        self.assertEqual(values["mean"].value, 3)
        self.assertEqual(values["sample_variance"].value, 2.5)
        self.assertEqual(values["iqr"].value, 2)
        self.assertEqual(values["mad"].value, 1)
        self.assertEqual(values["uniqueness"].value, 1)

    def test_empty_and_single_group_suppressed(self):
        for data in ([], [2], [None, None]):
            self.assertNotIn("mean", profile(data))

    def test_constant_and_mixed(self):
        values = profile([3, 3, 3, 3])
        self.assertEqual(values["sample_variance"].value, 0)
        self.assertEqual(values["mad_flags"].state, "not_available")
        self.assertNotIn("mean", profile([3, 6, "a", "b"]))

    def test_identifier_and_complementary_disclosure(self):
        self.assertNotIn("mean", profile([1, 2, 3, 4], label="Account_ID"))
        values = profile([1, 2, 3, 4, None])
        self.assertEqual(values["missing_rate"].state, "not_available")
        self.assertNotIn("mean", values)

    def test_reservoir_determinism(self):
        a = profile(list(range(100)), limit=16)
        b = profile(list(range(100)), limit=16)
        self.assertEqual(a["iqr"], b["iqr"])
        self.assertEqual(a["iqr"].state, "sampled")
        self.assertEqual(a["iqr"].n, 16)
        self.assertEqual(a["mean"].n, 100)
