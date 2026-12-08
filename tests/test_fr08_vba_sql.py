"""FR08 optional SQLGlot parsing and VBA/PowerQuery/DataModel inventory tests."""
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from check_environment import installed
from examples.generate_samples import SQL_SECRET, VBA_SECRET, write_sample
from src.analyzer import analyze, vba_static_targets
from src.models import Limits, Policy


class FR08SqlAndVbaTests(TestCase):
    @skipUnless(installed("sqlglot"), "requires sqlglot")
    def test_sqlglot_cte_multi_join_and_mutation_rejection(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            # Valid CTE + multi-join query with literal secret that must NEVER leak
            src = root / "cte.xlsx"
            cte_sql = (
                "WITH base AS (SELECT k, amt FROM dbo.A WHERE secret = '" + SQL_SECRET + "') "
                "SELECT b.k, COUNT(*), SUM(b.amt) FROM base b "
                "JOIN dbo.B b2 ON b.k = b2.k "
                "JOIN dbo.C c3 ON b2.k = c3.k "
                "GROUP BY b.k"
            )
            write_sample(src, extras=True, edits={
                "book/links.xml": lambda xml: xml.replace(
                    "SELECT SUM(Amount) FROM T JOIN U ON T.K=U.K WHERE T.X='ELCANARY_DB_PASSWORD' GROUP BY T.K",
                    cte_sql,
                )
            })
            with (patch("socket.socket", side_effect=AssertionError("net")),
                  patch("subprocess.Popen", side_effect=AssertionError("proc"))):
                with src.open("rb") as s:
                    res = analyze(s, Policy("structure"), Limits())
            conns = {(m.scope, m.label): m.value for m in res.rows["Connections"]}
            self.assertEqual(conns[("L001", "sql_joins")], 2)
            self.assertEqual(conns[("L001", "sql_group_by")], 1)
            self.assertEqual(conns[("L001", "sql_aggregates")], 2)
            self.assertEqual(conns[("L001", "sql_tables")], 4)
            self.assertEqual(conns[("L001", "sql_statement")], "static_query")
            self.assertNotIn(SQL_SECRET, repr(res.rows["Connections"]))

            # DML/DDL or multi-statement commands must be rejected as sql_unsupported
            for idx, unsafe_sql in enumerate(("DELETE FROM dbo.A; SELECT 1", "DROP TABLE dbo.A", "EXEC sp_who")):
                bad_src = root / f"unsafe_sql_{idx}.xlsx"
                write_sample(bad_src, extras=True, edits={
                    "book/links.xml": lambda xml, q=unsafe_sql: xml.replace(
                        "SELECT SUM(Amount) FROM T JOIN U ON T.K=U.K WHERE T.X='ELCANARY_DB_PASSWORD' GROUP BY T.K",
                        q,
                    )
                })
                with bad_src.open("rb") as s:
                    bad_res = analyze(s, Policy("structure"), Limits())
                self.assertIn("sql_unsupported", bad_res.partial)

    def test_vba_and_binary_inventory_only_when_oletools_absent(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            src = Path(d) / "macro_pq.xlsm"
            write_sample(src, extras=True)
            with patch.dict(sys.modules, {"olefile": None, "oletools": None}):
                with src.open("rb") as s:
                    res = analyze(s, Policy("structure"), Limits())
            macros = {m.label: (m.value, m.state, m.note) for m in res.rows["Macros"]}
            self.assertEqual(macros["vba"], (1, "detected_not_parsed", "vba_dependency"))
            self.assertIn("vba_dependency", res.partial)
            self.assertIn("binary_components", res.partial)
            struct = {m.label: (m.value, m.state) for m in res.rows["Structure"]}
            self.assertEqual(struct["power_query"], (2, "detected_not_parsed"))
            self.assertEqual(struct["data_model"], (1, "detected_not_parsed"))
            self.assertNotIn(VBA_SECRET, repr(res.rows))

    def test_vba_static_tokenizer_ignores_comments_and_strings(self):
        code = (
            'Public Sub RefreshData()\n'
            '  Call HelperProc\n'
            '  Worksheets("Orders").Activate\n'
            '  \' Call FakeProc : Sheets("SecretSheet")\n'
            '  Rem Worksheets("SecretSheet")\n'
            'End Sub\n'
            'Private Function HelperProc() As Long\n'
            '  HelperProc = 1\n'
            'End Function\n'
        )
        procs, calls, sheets, clean = vba_static_targets(code, {"orders": "S001", "secretsheet": "S002"})
        self.assertEqual((procs, calls, sheets), (2, 1, {"S001"}))
        self.assertNotIn("SecretSheet", clean)
