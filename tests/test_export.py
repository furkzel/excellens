from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import json
import sqlite3

from examples.generate_samples import write_architecture_sample, write_sample
from src import exporter
from src.security import AuditError
from test_cli import call


class ExportTests(TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.source=self.root/"test.xlsx"
        self.output=self.root/"reports"
        self.output.mkdir()
        write_architecture_sample(self.source)

    def args(self, mode):
        return [str(self.source),"--mode",mode,"--output",str(self.output)]

    def exported(self, *extra, status=3):
        before=set(self.output.iterdir())
        code, out, err=call(self.args("export")+["--allow-data-export",*extra])
        self.assertEqual(code,status,err)
        after=set(self.output.iterdir())-before
        if status in (0,3):
            self.assertEqual(len(after),1,err)
            return after.pop()
        self.assertFalse(after)

    def plan(self, operation):
        status, _, err=call(self.args("architecture")+["--emit-plan"])
        self.assertEqual(status,3,err)
        path=next(self.output.glob("ExcelLens-*/model_plan.json"))
        plan=json.loads(path.read_text(encoding="utf-8"))
        self.assertFalse(plan["approved"])
        self.assertFalse(plan["internal_names"])
        plan["approved"]=True
        if operation:
            next(item for item in plan["operations"] if item["op"]==operation)["approved"]=True
        return plan

    def save_plan(self, data):
        path=self.root/"approved.json"
        path.write_text(json.dumps(data,ensure_ascii=False),encoding="utf-8")
        return str(path)

    def test_explicit_permissions_and_distinct_policy(self):
        self.assertEqual(call(self.args("export"))[0],2)
        self.assertEqual(call(self.args("architecture")+["--report-policy","internal"])[0],2)
        self.assertEqual(call(self.args("architecture")+["--allow-data-export"])[0],2)
        self.assertFalse(list(self.output.iterdir()))

    def test_canonical_types_coordinates_manifest_and_no_source_copy(self):
        first=sha256(self.source.read_bytes()).hexdigest()
        stage=self.exported("--region","S005/T001")
        manifest=json.loads((stage/"manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["source_sha256"],first)
        for name, hash in manifest["files"].items():
            self.assertEqual(hash,sha256((stage/name).read_bytes()).hexdigest())
        self.assertFalse(list(stage.rglob("*.xlsx")))
        self.assertEqual(sha256(self.source.read_bytes()).hexdigest(),first)
        mapping=json.loads((stage/"documentation/source_mapping.json").read_text(encoding="utf-8"))
        self.assertEqual(mapping["date_system"],1904)
        with closing(sqlite3.connect(stage/"extracted/tables.sqlite")) as db:
            rows=db.execute("SELECT * FROM S005_T001 ORDER BY source_row").fetchall()
        self.assertEqual([(r,p) for r,p,_ in rows],[(2,1),(3,0),(4,1),(5,1)])
        values = {c[0]:c for c in json.loads(rows[0][2])}
        self.assertEqual(values[1][1:4],["text","000012","inlineStr"])
        self.assertEqual(values[2][4],"0012.1250000000000000012300")
        self.assertEqual(values[3][1],"date")
        self.assertEqual(values[3][6],14)
        self.assertEqual(values[4][1:4],["boolean","1","b"])
        self.assertEqual(values[5][1:3],["error","#DIV/0!"])
        self.assertEqual(values[6][1:3],["text",""])
        self.assertEqual(values[7][2],"SYNTH Çağrı Ω")
        later={c[0]:c for c in json.loads(rows[2][2])}
        self.assertEqual(later[3][1],"blank")
        v=json.loads((stage/"documentation/validation.json").read_text(encoding="utf-8"))
        self.assertEqual(v["regions"]["S005/T001"]["columns_reconciled"][1]["exact_decimal_total"],
                         "12.1250000000000000012300")

    def test_formula_passive_permission_and_cache(self):
        self.source=self.root/"formula.xlsx"
        write_architecture_sample(self.source,formula_cells=True)
        self.exported("--region","S001/T001",status=2)
        output=self.exported("--region","S001/T001","--allow-formula-data")
        with closing(sqlite3.connect(output/"extracted/tables.sqlite")) as db:
            row=db.execute("SELECT cells FROM S001_T001 WHERE source_row=2").fetchone()[0]
        amount=next(c for c in json.loads(row) if c[0]==3)
        self.assertEqual(amount[8:10],["Baseline+10",False])

    def test_cached_and_shared_formula_metadata_remains_passive(self):
        self.source=self.root/"legacy-formulas.xlsx"
        write_sample(self.source)
        output=self.exported("--region","S001/T001","--allow-formula-data")
        with closing(sqlite3.connect(output/"extracted/tables.sqlite")) as db:
            rows=db.execute("SELECT cells FROM S001_T001 WHERE source_row IN (2,3) ORDER BY source_row").fetchall()
        first, follower=(next(c for c in json.loads(payload) if c[0]==6) for (payload,) in rows)
        self.assertTrue(first[9])
        self.assertTrue(follower[9])
        self.assertEqual(follower[8],"")
        self.assertIn(["t","shared"], follower[10])

    def test_duplicate_multiplicity_and_constant_redaction(self):
        from openpyxl import Workbook
        from openpyxl.worksheet.table import Table
        self.source=self.root/"duplicate.xlsx"
        book=Workbook()
        sheet=book.active
        sheet.append(("Sample ID","Amount"))
        for _ in range(12):
            sheet.append(("CANARY_DUPLICATE_VALUE",73129))
        sheet.add_table(Table(displayName="DuplicateTable",ref="A1:B13"))
        book.save(self.source)
        book.close()
        stage=self.exported("--region","S001/T001",status=0)
        with closing(sqlite3.connect(stage/"extracted/tables.sqlite")) as db:
            self.assertEqual(db.execute("SELECT count(*),count(DISTINCT cells) FROM S001_T001").fetchone(),(12,1))
        html=(stage/"report.html").read_text(encoding="utf8")
        self.assertNotIn("73129",html)
        self.assertNotIn("CANARY_DUPLICATE_VALUE",html)

    def test_hidden_column_aborts_selected_extraction(self):
        from openpyxl import Workbook
        from openpyxl.worksheet.table import Table
        self.source=self.root/"hidden.xlsx"
        book=Workbook()
        sheet=book.active
        sheet.append(("ID","Amount"))
        for row in range(12):
            sheet.append((f"S{row}",row*10))
        sheet.column_dimensions["B"].hidden=True
        sheet.add_table(Table(displayName="Restricted",ref="A1:B13"))
        book.save(self.source)
        book.close()
        self.exported("--region","S001/T001",status=4)

    def test_approved_lossless_projection(self):
        approved=self.plan("decompose")
        stage=self.exported("--plan",self.save_plan(approved))
        with closing(sqlite3.connect(stage/"model/data_model.sqlite")) as db:
            rows=db.execute("SELECT count(*) FROM M_S001_T001_base JOIN M_S001_T001_dim USING(join_key)").fetchone()
        self.assertEqual(rows,(36,))
        self.assertIn("CREATE TABLE", (stage/"model/schema.sql").read_text(encoding="utf8"))

    def test_approved_append_preserves_source_ids(self):
        approved=self.plan("append")
        stage=self.exported("--plan",self.save_plan(approved))
        with closing(sqlite3.connect(stage/"model/data_model.sqlite")) as db:
            rows=db.execute("SELECT source_region,count(*) FROM M_S001_T001 GROUP BY source_region").fetchall()
        self.assertEqual(rows,[("S001/T001",36),("S003/T001",36)])

    def test_approved_reorder_does_not_drop_fields(self):
        approved=self.plan("reorder")
        stage=self.exported("--plan",self.save_plan(approved))
        with closing(sqlite3.connect(stage/"model/data_model.sqlite")) as db:
            payload=db.execute("SELECT cells FROM M_S001_T001 WHERE source_row=2").fetchone()[0]
        self.assertEqual([v[0] for v in json.loads(payload)],[4,1,2,3])

    def test_approved_rename_preserves_all_rows(self):
        approved=self.plan("rename")
        stage=self.exported("--plan",self.save_plan(approved))
        with (closing(sqlite3.connect(stage/"extracted/tables.sqlite")) as source,
              closing(sqlite3.connect(stage/"model/data_model.sqlite")) as target):
            rows=source.execute("SELECT * FROM S001_T001 ORDER BY source_row").fetchall()
            self.assertEqual(rows,target.execute("SELECT * FROM M_S001_T001 ORDER BY source_row").fetchall())
            self.assertEqual(len(rows),36)

    def test_lossless_join_oracle_rejects_conflicting_dependency(self):
        with closing(sqlite3.connect(":memory:")) as source, closing(sqlite3.connect(":memory:")) as target:
            source.execute("CREATE TABLE S001_T001 (source_row INTEGER, row_present INTEGER, cells TEXT)")
            for index, label in enumerate(("First", "Second"), 1):
                source.execute("INSERT INTO S001_T001 VALUES (?,?,?)",
                               (index,1,json.dumps([[1,"text","SameKey"],[2,"text",label]])))
            with self.assertRaisesRegex(AuditError,"lossless_join"):
                exporter.decompose(source,target,"S001/T001","M_S001_T001",1,2)

    def test_invalid_plan_approval_stale_mapping_and_code(self):
        approved=self.plan("rename")
        stale=dict(approved,source_sha256="0"*64)
        self.exported("--plan",self.save_plan(stale),status=4)
        approved["approved"]=False
        self.exported("--plan",self.save_plan(approved),status=2)
        approved["approved"]=True
        operation=next(op for op in approved["operations"] if op["approved"])
        operation["op"]="sql"
        operation["command"]="SELECT unsafe"
        self.exported("--plan",self.save_plan(approved),status=4)
        operation["op"]="rename"
        del operation["command"]
        approved["regions"][0]["left"]=80
        self.exported("--plan",self.save_plan(approved),status=4)

    def test_conflicting_transforms_and_malicious_mapping(self):
        approved=self.plan("append")
        next(operation for operation in approved["operations"] if operation["op"]=="rename")["approved"]=True
        self.exported("--plan",self.save_plan(approved),status=4)
        self.exported("--region","../escape",status=2)

    def test_overlap_and_scan_limit_rejected(self):
        self.source=self.root/"overlap.xlsx"
        write_architecture_sample(self.source,overlap=True)
        self.exported("--region","S002/T001",status=4)
        self.exported("--max-cells","3",status=4)

    def test_disk_interrupt_mutation_and_row_tamper_roll_back(self):
        with patch("src.exporter.disk_usage",return_value=SimpleNamespace(free=1)):
            self.exported("--region","S005/T001",status=5)
        with patch("main.extract",side_effect=KeyboardInterrupt):
            self.exported("--region","S005/T001",status=130)
        write=exporter.write_extracted
        def corrupt(connection, rows, selected, limits):
            write(connection,rows,selected,limits)
            connection.execute("UPDATE S005_T001 SET cells='[]' WHERE source_row=2")
            connection.commit()
        with patch("src.exporter.write_extracted",side_effect=corrupt):
            self.exported("--region","S005/T001",status=4)
        extract=exporter.extract
        def mutate(*arguments):
            extract(*arguments)
            with self.source.open("ab") as stream:
                stream.write(b"changed")
        with patch("main.extract",side_effect=mutate):
            self.exported("--region","S005/T001",status=4)
