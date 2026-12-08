from collections import Counter
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
from zipfile import ZipFile

from examples.generate_samples import PERSON, SQL_SECRET, write_architecture_sample, write_sample
from src.analyzer import analyze, vba_static_targets
from src.intelligence import concept, conflict, jaccard, tokens
from src.models import Limits, Policy
from src.optimizer import entropy, functional_dependency, inclusion, uniqueness
from src.reporter import write_html, write_xlsx
from check_environment import installed
from test_cli import call


class RelationalOracles(TestCase):
    def test_static_vba_candidate_tokenizer_fixture_only(self):
        snippet = ('Sub First()\nCall Second\nWorksheets("Visible").Refresh\n'
                   "' Call Second: Sheets(""Hidden"")\nEnd Sub\nSub Second()\nEnd Sub")
        total, calls, sheets, _ = vba_static_targets(snippet, {"visible":"S001"})
        self.assertEqual((total,calls,sheets),(2,1,{"S001"}))

    def test_disclosure_and_negative_semantics(self):
        self.assertEqual(concept("GWP"), "GWP")
        self.assertEqual(concept("GrossWrittenPremium"), "GWP")
        self.assertEqual(concept("Brüt Üretim"), "GWP")
        self.assertIsNone(concept("Net Earned Premium"))
        self.assertIsNone(concept("UnknownPhrase"))
        self.assertTrue(conflict(tokens("Paid Costs EUR"), tokens("Incurred Costs USD")))
        self.assertTrue(conflict(tokens("Monthly Actual"), tokens("Annual Actual")))
        self.assertFalse(conflict(tokens("Gross Written Premium"), tokens("Brüt Üretim")))
        self.assertIsNone(jaccard(set(), set()))
        self.assertEqual(jaccard({"a","b"},{"a","c"}), 1/3)

    def test_exact_inclusion_multiplicity_and_orphans(self):
        left = Counter(a=3, b=1, orphan=1)
        right = Counter(a=2, b=2)
        self.assertEqual(inclusion(left, right), (2/3, 4/5, 1, "many_to_many"))
        self.assertEqual(inclusion(left, Counter()), (0, 0, 5, "unmatched"))
        self.assertEqual(inclusion(Counter(), right), (None, None, 0, "unavailable"))
        self.assertEqual(inclusion(Counter(a=2,b=3), Counter(a=1,b=1))[3], "many_to_one")

    def test_exact_fd_null_and_entropy_oracle(self):
        data = [("a",1),("a",1),("b",2),("b",3),(None,3),("c",None)]
        self.assertEqual(functional_dependency(data,(0,),1), (2,1,2))
        self.assertEqual(uniqueness(["a","b","b",None])[:2], (2/3,3))
        self.assertEqual(entropy(Counter(x=2,y=2)), 1)
        self.assertIsNone(entropy(Counter()))


class ArchitectureTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root/"synthetic.xlsx"
        write_architecture_sample(self.source)

    def inspect_result(self, *, mode="architecture", report="redacted", limits=Limits()):
        with self.source.open("rb") as stream:
            return analyze(stream, Policy(mode, report_policy=report), limits)

    def test_regions_late_parallel_and_footer(self):
        result = self.inspect_result()
        layout = [r for r in result.regions if r.sheet == "S004"]
        self.assertEqual([(r.header,r.first,r.last,r.left,r.right) for r in layout],
                         [(40,41,52,1,2),(40,41,52,4,5),(40,41,52,8,9),(70,71,82,1,2)])
        self.assertEqual(layout[0].reason, "footer_excluded")
        self.assertEqual([r.kind for r in layout], ["inferred"]*4)
        self.assertEqual(result.regions[0].kind, "explicit")

    def test_merged_heading_and_repeated_header(self):
        from openpyxl import Workbook
        self.source=self.root/"headings.xlsx"
        book=Workbook()
        sheet=book.active
        sheet["A40"]="SYNTH merged title"
        sheet.merge_cells("A40:B40")
        for base in (41,47):
            sheet.cell(base,1,"Account ID")
            sheet.cell(base,2,"Amount")
            for row in range(base+1,base+6):
                sheet.cell(row,1,f"X{row}")
                sheet.cell(row,2,row*21)
        book.save(self.source)
        book.close()
        regions=self.inspect_result().regions
        self.assertEqual([(r.header,r.first,r.last) for r in regions],[(40,42,46),(47,48,52)])
        self.assertEqual(regions[0].heading_parts[0],(40,("SYNTH merged title",)))
        self.assertEqual(regions[0].reason,"repeated_header_split")

    def test_architecture_fixture_reproducible(self):
        other=self.root/"copy.xlsx"
        write_architecture_sample(other)
        self.assertEqual(self.source.read_bytes(),other.read_bytes())

    def test_scoped_named_structured_and_typed_unresolved(self):
        result = self.inspect_result()
        formulas = {m.label:m.value for m in result.rows["Formulas"]}
        self.assertGreaterEqual(formulas["resolved_named"],2)
        self.assertEqual(formulas["resolved_structured"],1)
        for kind in ("dynamic","three_d","spill","external"):
            self.assertGreaterEqual(formulas[kind],1)
        arcs = {(m.scope,m.value) for m in result.rows["Dependencies"] if m.label=="source_to_dependent"}
        self.assertIn(("S001","S006"),arcs)
        self.assertIn(("S003","S006"),arcs)

    def test_scope_specific_kpi_and_verified_key_observations(self):
        result = self.inspect_result()
        self.assertIn(("S001/T001/C001","S002/T001/C001"), result.joins)
        related = [m for m in result.rows["Relationships"] if m.scope ==
                   "S001/T001/C001 → S002/T001/C001"]
        self.assertIn(("inclusion",1,"exact"), [(m.label,m.value,m.state) for m in related])
        gwp = [m.scope for m in result.rows["KPI Candidates"] if m.label=="GWP"]
        self.assertEqual(gwp,["S004/T002/C001","S004/T003/C001"])
        self.assertTrue(any(op["op"]=="decompose" for op in result.proposals))
        self.assertTrue(any(op["op"]=="append" for op in result.proposals))

    def test_sample_is_labeled_and_never_recommends_an_exact_fk(self):
        result = self.inspect_result(limits=replace(Limits(), relation_rows=12))
        self.assertEqual(result.regions[0].coverage,"sampled")
        self.assertFalse(any(source.startswith("S001/T001/") for source, _ in result.joins))
        self.assertTrue(any(m.state=="sampled" for m in result.rows["Relationships"]))

    def test_composite_key_with_no_single_key(self):
        from openpyxl import Workbook
        from openpyxl.worksheet.table import Table
        path=self.root/"pairs.xlsx"
        workbook=Workbook()
        sheet=workbook.active
        sheet.append(("Left ID","Right ID"))
        for a in range(4):
            for b in range(5):
                sheet.append((f"A{a}",f"B{b}"))
        sheet.add_table(Table(displayName="Pairs",ref="A1:B21"))
        workbook.save(path)
        workbook.close()
        with path.open("rb") as stream:
            result=analyze(stream,Policy("architecture"),Limits())
        keys=[m for m in result.rows["Relationships"] if m.label in ("composite_key","single_key")]
        self.assertEqual([(m.label,m.value,m.state) for m in keys],
                         [("composite_key","C001+C002","exact")])

    def test_policies_svg_and_literal_xlsx(self):
        from openpyxl import load_workbook
        self.source = self.root/"hidden.xlsx"
        write_architecture_sample(self.source, private_cells=True)
        for policy in ("redacted","internal"):
            result=self.inspect_result(report=policy)
            html=self.root/f"{policy}.html"
            xlsx=self.root/f"{policy}.xlsx"
            write_html(html,result,"en")
            write_xlsx(xlsx,result,"en")
            text=html.read_text(encoding="utf-8")
            self.assertIn("<svg",text)
            self.assertIn("marker-end",text)
            self.assertNotIn("<SYNTH_Orders>",text)
            self.assertNotIn(PERSON,text)
            self.assertNotIn("SYNTH_DISABLED_CANARY",text)
            self.assertNotIn("SYNTH_HIDDEN_VALUE",text)
            self.assertNotIn("SYNTH INTERNAL ALPHA",text)
            self.assertEqual("&lt;SYNTH_Orders&gt;" in text,policy=="internal")
            book=load_workbook(xlsx)
            try:
                self.assertIn("Profile Detail",book.sheetnames)
                self.assertIn("Relationships",book.sheetnames)
                for tab in book:
                    self.assertFalse(any(cell.data_type=="f" or cell.hyperlink for row in tab for cell in row))
                    self.assertTrue(tab.freeze_panes and tab.auto_filter.ref)
                ranges=[tuple(cell.value for cell in row) for row in book["Relationships"]]
                self.assertTrue(any(1 in row and "exact" in row for row in ranges))
            finally:
                book.close()
            with ZipFile(xlsx) as package:
                self.assertFalse(any("externallink" in name.lower() or "vba" in name.lower()
                                     for name in package.namelist()))
                self.assertFalse(any(b"SYNTH_DISABLED_CANARY" in package.read(name) for name in package.namelist()))

    @skipUnless(installed("sqlglot"), "optional sqlglot wheel")
    def test_real_static_sql_parsing_without_literals(self):
        source=self.root/"query.xlsx"
        write_sample(source,extras=True)
        self.source=source
        result=self.inspect_result(mode="structure")
        measures = {m.label:m.value for m in result.rows["Connections"]}
        self.assertEqual([measures[k] for k in ("sql_joins","sql_group_by","sql_aggregates","sql_tables")],
                         [1,1,1,2])
        self.assertNotIn("sql_dependency",result.partial)
        self.assertNotIn(SQL_SECRET,repr(result.rows["Connections"]))

    def test_no_runtime_network_or_subprocess_in_advanced_modes(self):
        with (patch("socket.socket",side_effect=AssertionError) as sock,
              patch("urllib.request.urlopen",side_effect=AssertionError) as http,
              patch("subprocess.Popen",side_effect=AssertionError) as process):
            self.assertEqual(call([str(self.source),"--mode","architecture","--format","both",
                                   "--output",str(self.root)])[0],3)
            self.assertEqual(call([str(self.source),"--mode","export","--format","both","--output",
                                   str(self.root),"--allow-data-export"])[0],3)
            for method in (sock,http,process):
                method.assert_not_called()

    def test_large_profile_keeps_caps_and_bounded_overrides(self):
        self.assertEqual(Limits.for_profile("standard").cells,20_000_000)
        self.assertEqual(Limits.for_profile("large").cells,75_000_000)
        result=self.inspect_result(limits=replace(Limits.for_profile("large"),cells=4))
        self.assertIn("cell_budget",result.partial)
        self.assertTrue(result.export_blocks)
