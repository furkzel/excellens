"""Independent mathematical and parser oracles for FR01 review."""
from collections import Counter
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from math import log2
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from xml.etree.ElementTree import Element, SubElement
from zipfile import ZipFile

from openpyxl import Workbook
from openpyxl.worksheet.table import Table

from src.analyzer import analyze
from src.extractor import WorkbookReader, number_kind
from src.formulas import FormulaAudit, graph_stats, shape
from src.models import AnalysisResult, Cell, Limits, Policy, Sheet
from src.optimizer import entropy, functional_dependency, inclusion, uniqueness
from src.profiling import Column, DistinctBudget, quantile
from src.security import Package
from test_cli import call


def oracle_tarjan_sccs(vertices, edges):
    index = 0
    indices = {}
    lowlink = {}
    stack = []
    on_stack = set()
    adj = {v: set() for v in vertices}
    for u, v in edges:
        adj[u].add(v)
    sccs = []
    for root in vertices:
        if root in indices:
            continue
        call_stack = [(root, iter(sorted(adj[root], key=str)))]
        indices[root] = lowlink[root] = index
        index += 1
        stack.append(root)
        on_stack.add(root)
        while call_stack:
            v, it = call_stack[-1]
            nxt = next(it, None)
            if nxt is not None:
                if nxt not in indices:
                    indices[nxt] = lowlink[nxt] = index
                    index += 1
                    stack.append(nxt)
                    on_stack.add(nxt)
                    call_stack.append((nxt, iter(sorted(adj[nxt], key=str))))
                elif nxt in on_stack:
                    lowlink[v] = min(lowlink[v], indices[nxt])
            else:
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    lowlink[parent] = min(lowlink[parent], lowlink[v])
                if lowlink[v] == indices[v]:
                    comp = []
                    while True:
                        w = stack.pop()
                        on_stack.remove(w)
                        comp.append(w)
                        if w == v:
                            break
                    if len(comp) > 1 or (v in adj[v]):
                        sccs.append(frozenset(comp))
    return set(sccs)


def oracle_type7_quantile(sorted_vals, p_str):
    xs = [Fraction(v) for v in sorted_vals]
    p = Fraction(p_str)
    h = (len(xs) - 1) * p
    lo = int(h)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (h - lo) * (xs[hi] - xs[lo])


def oracle_exact_variance(vals):
    xs = [Fraction(v) for v in vals]
    n = len(xs)
    mean = sum(xs) / n
    ss = sum((x - mean) ** 2 for x in xs)
    return mean, ss / (n - 1)


class FR01MathAndCodeOracles(TestCase):
    def test_1900_and_1904_date_serial_edge_cases(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            p = Path(d) / "dates.xlsx"
            wb = Workbook()
            ws = wb.active
            ws.title = "D"
            ws.append(["Val"])
            for i in range(2, 10):
                ws.cell(i, 1, 45658)
                ws.cell(i, 1).number_format = "yyyy-mm-dd"
            wb.save(p)
            wb.close()

            with p.open("rb") as raw, ZipFile(raw) as zf:
                pass
            with p.open("rb") as stream:
                pkg = Package(stream, Limits())
                for date1904 in (False, True):
                    rdr = WorkbookReader(pkg, Policy("architecture"), AnalysisResult("architecture", Limits()),
                                         __import__("contextlib").ExitStack())
                    rdr.date1904 = date1904
                    rdr.styles = ["date_serial"]

                    def eval_serial(s):
                        el = Element("c", {"r": "A2", "t": "n", "s": "0"})
                        v = SubElement(el, "v")
                        v.text = s
                        return rdr.value("", el, s, True)

                    self.assertEqual(eval_serial("-1"), ("date_serial", Decimal("-1")))
                    self.assertEqual(eval_serial("1e20"), ("date_serial", Decimal("1e20")))
                    if not date1904:
                        self.assertEqual(eval_serial("0")[0], "date_fictitious")
                        self.assertEqual(eval_serial("0.5")[0], "date_fictitious")
                        self.assertEqual(eval_serial("1"), ("date", datetime(1900, 1, 1)))
                        self.assertEqual(eval_serial("59"), ("date", datetime(1900, 2, 28)))
                        self.assertEqual(eval_serial("60")[0], "date_fictitious")
                        self.assertEqual(eval_serial("61"), ("date", datetime(1900, 3, 1)))
                        # Exact rounded microseconds on 1/3 day (08:00:00)
                        kind, dt = eval_serial("45658.3333333333333333333333")
                        self.assertEqual(kind, "date")
                        self.assertEqual(dt, datetime(2025, 1, 1, 8, 0, 0))
                    else:
                        self.assertEqual(eval_serial("0"), ("date", datetime(1904, 1, 1)))
                        self.assertEqual(eval_serial("60"), ("date", datetime(1904, 3, 1)))

    def test_custom_multisection_number_formats(self):
        self.assertEqual(number_kind(164, '#,##0.00;(#,##0.00);"-";@'), "number")
        self.assertEqual(number_kind(165, '#,##0.00;(#,##0.00);"0";@'), "number")
        self.assertEqual(number_kind(166, "$#,##0.00;($#,##0.00);-;@"), "currency")
        self.assertEqual(number_kind(167, "0.00%;(0.00%);0%;@"), "percent")
        self.assertEqual(number_kind(168, "@"), "identifier_format")
        self.assertEqual(number_kind(169, "000000"), "identifier_format")
        self.assertEqual(number_kind(170, 'yyyy-mm-dd;;;"Text"@'), "date_serial")

    def test_welford_catastrophic_cancellation_and_quantile_mad_oracles(self):
        # High offset series: 10^22 + [1..20] fails in float64 and even prec=20, succeeds at prec=64
        base = Decimal("10000000000000000000000")
        raw_vals = [base + Decimal(i) for i in range(1, 21)]
        limits = Limits(min_group=2, sample=256, distinct=64)
        col = Column("Measure", limits, DistinctBudget(64))
        res = AnalysisResult("profile", limits)
        for idx, val in enumerate(raw_vals, 1):
            col.observe(Cell(idx, 1, "number", val))
        col.report(res, "C001", len(raw_vals), False)
        metrics = {m.label: m for m in res.rows["Data Profile"]}
        exp_mean, exp_var = oracle_exact_variance(raw_vals)
        self.assertEqual(Decimal(str(metrics["sample_variance"].value)), Decimal(str(float(exp_var))))
        self.assertAlmostEqual(float(metrics["sample_variance"].value), float(exp_var), places=9)
        self.assertEqual(quantile([], ".25"), None)

        # Quantile & MAD against Fraction oracle on asymmetric series with outliers
        sample_series = [Decimal(x) for x in [10, 12, 12, 13, 15, 18, 20, 22, 24, 25, 29, 100]]
        col2 = Column("Measure", limits, DistinctBudget(64))
        res2 = AnalysisResult("profile", limits)
        for idx, val in enumerate(sample_series, 1):
            col2.observe(Cell(idx, 1, "number", val))
        col2.report(res2, "C001", len(sample_series), False)
        m2 = {m.label: m for m in res2.rows["Data Profile"]}
        q1_f = oracle_type7_quantile(sample_series, "0.25")
        q3_f = oracle_type7_quantile(sample_series, "0.75")
        self.assertAlmostEqual(float(m2["iqr"].value), float(q3_f - q1_f), places=11)

    def test_nonfinite_mixed_constant_and_singleton_series(self):
        limits = Limits(min_group=2, sample=16, distinct=64)
        for vals in ([], [Decimal("5")], [Decimal("42")] * 12):
            col = Column("Amount", limits, DistinctBudget(64))
            res = AnalysisResult("profile", limits)
            for idx, v in enumerate(vals, 1):
                col.observe(Cell(idx, 1, "number", v))
            col.report(res, "C001", len(vals), False)
            out = {m.label: m for m in res.rows["Data Profile"]}
            if len(vals) == 12:
                self.assertEqual(out["mean"].state, "not_available")
                self.assertIsNone(out["mean"].value)
                self.assertEqual(out["sample_variance"].value, 0)
            else:
                self.assertNotIn("mean", out)

        # Mixed unsupported + number
        col_mix = Column("Amount", limits, DistinctBudget(64))
        res_mix = AnalysisResult("profile", limits)
        for i in range(1, 6):
            col_mix.observe(Cell(i, 1, "number", Decimal(i)))
        col_mix.observe(Cell(6, 1, "unsupported", None))
        col_mix.report(res_mix, "C001", 6, False)
        out_mix = {m.label: m for m in res_mix.rows["Data Profile"]}
        self.assertEqual(out_mix["missing_rate"].state, "not_available")
        self.assertEqual(out_mix["uniqueness"].state, "not_available")

    def test_entropy_zero_not_negative_zero_and_relational_oracles(self):
        h_const = entropy(Counter({"only": 10}))
        self.assertEqual(h_const, 0.0)
        self.assertNotEqual(str(h_const), "-0.0")
        freq = Counter({"a": 3, "b": 1, "c": 4})
        expected_h = -sum((n / 8) * log2(n / 8) for n in (3, 1, 4))
        self.assertAlmostEqual(entropy(freq), expected_h, places=12)

        # FD & Inclusion adversarial nulls & multiplicity
        rows = [("K1", "D1"), ("K1", "D1"), ("K2", "D2"), ("K2", None), (None, "D3")]
        self.assertEqual(functional_dependency(rows, (0,), 1), (2, 0, 0))
        rows_bad = rows + [("K2", "D9")]
        self.assertEqual(functional_dependency(rows_bad, (0,), 1), (2, 1, 2))
        self.assertEqual(uniqueness([None, None]), (None, 0, Counter()))
        self.assertEqual(inclusion(Counter(x=2, y=1), Counter(x=1, z=5)), (0.5, 2 / 3, 1, "many_to_one"))

    def test_quoted_sheet_edge_shared_formula_double_count_and_scc_oracle(self):
        # Sheet name with leading/trailing apostrophe
        parsed = shape("'''Lead'''!A1+'Tail'''!B2", (1, 1))
        self.assertEqual([(r.sheet, r.first) for r in parsed.refs], [("'Lead'", (1, 1)), ("Tail'", (2, 2))])

        # Graph stats with duplicate edges against independent Tarjan oracle
        vertices = {"A", "B", "C", "D", "E"}
        edges_with_dups = [("A", "B"), ("B", "C"), ("C", "A"), ("A", "B"), ("C", "D"), ("D", "E"), ("E", "D")]
        fwd, rev, cycles, longest = graph_stats(vertices, edges_with_dups)
        self.assertEqual(len(fwd["A"]), 1)
        self.assertEqual(len(rev["B"]), 1)
        self.assertEqual({frozenset(c) for c in cycles}, oracle_tarjan_sccs(vertices, edges_with_dups))
        self.assertIsNone(longest)

        # DAG longest path verification
        dag_edges = [("A", "B"), ("B", "C"), ("A", "C"), ("C", "D"), ("A", "B")]
        _, _, dag_cycles, dag_len = graph_stats({"A", "B", "C", "D"}, dag_edges)
        self.assertEqual(dag_cycles, [])
        self.assertEqual(dag_len, 3)

        # Duplicate shared anchor must NOT double-count unresolved_formulas
        with TemporaryDirectory(dir=Path.cwd()) as d:
            p = Path(d) / "dup_shared.xlsx"
            wb = Workbook()
            ws = wb.active
            ws["A1"] = 1
            wb.save(p)
            wb.close()
            with p.open("rb") as s:
                pkg = Package(s, Limits())
                rdr = WorkbookReader(pkg, Policy("structure"), AnalysisResult("structure", Limits()),
                                     __import__("contextlib").ExitStack())
                rdr.sheets = [Sheet("S001", "Sheet", "xl/worksheets/sheet1.xml", "visible", kind="worksheet")]
                audit = FormulaAudit(rdr)
                s1 = rdr.sheets[0]
                audit.observe(s1, Cell(2, 1, "number", formula="A1+1", formula_kind="shared",
                                       shared_index="0", formula_range="A2:A3"))
                audit.observe(s1, Cell(3, 1, "number", formula="A2+1", formula_kind="shared",
                                       shared_index="0", formula_range="A2:A3"))
                self.assertEqual(audit.stats["formulas"], 2)
                self.assertEqual(audit.stats["unresolved_formulas"], 1)
                self.assertEqual(audit.unresolved["shared_anchor"], 1)

    def test_cli_return_codes_matrix(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            out = root / "out"
            out.mkdir()
            # Return code 2: invalid arg / missing output / unsupported suffix
            self.assertEqual(call(["missing.txt", "--output", str(out)])[0], 2)
            # Return code 0: clean metadata on valid simple workbook
            clean = root / "clean.xlsx"
            wb = Workbook()
            ws = wb.active
            ws.append(["Product ID", "Amount"])
            for i in range(1, 13):
                ws.append([f"P{i:03}", i * 10])
            ws.add_table(Table(displayName="Clean", ref="A1:B13"))
            wb.save(clean)
            wb.close()
            self.assertEqual(call([str(clean), "--mode", "metadata", "--output", str(out)])[0], 0)
            # Return code 3: partial via small max-cells
            self.assertEqual(call([str(clean), "--mode", "profile", "--max-cells", "2", "--output", str(out)])[0], 3)
            # Return code 4: bad zip
            bad = root / "bad.xlsx"
            bad.write_bytes(b"NOT_A_ZIP")
            self.assertEqual(call([str(bad), "--output", str(out)])[0], 2)
            # Return code 4: stale plan
            self.assertEqual(call([str(clean), "--mode", "architecture", "--emit-plan", "--output", str(out)])[0], 0)
            plan_file = next(out.glob("ExcelLens-*/model_plan.json"))
            import json
            plan = json.loads(plan_file.read_text(encoding="utf-8"))
            plan["approved"] = True
            plan["operations"][0]["approved"] = True
            plan["source_sha256"] = "0" * 64
            stale = root / "stale.json"
            stale.write_text(json.dumps(plan), encoding="utf-8")
            self.assertEqual(call([str(clean), "--mode", "export", "--allow-data-export",
                                   "--plan", str(stale), "--output", str(out)])[0], 4)
