"""Generate streaming, deterministic synthetic OpenXML fixtures offline."""
import argparse
from pathlib import Path
import sys
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo
from xml.sax.saxutils import escape, quoteattr

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml."
PERSON = "ELCANARY_ÇAĞRI_KİŞİ"
SECRET_ID = "ELCANARY_999110"
FAKE_PATH = r"C:\ELCANARY_Local\Example.xlsx"
SQL_SECRET = "ELCANARY_DB_PASSWORD"
VBA_SECRET = "ELCANARY_MACRO_TEXT"
INJECTION = '<img src="https://example.invalid/ELCANARY_BAD" onerror="alert(1)">'
HEADER = ("Actual", "Budget", "Synthetic ID", "Growth oranı", "Entry date", "Bütçe sapma", "Status")


def info(path):
    entry = ZipInfo(path, (2025, 1, 1, 0, 0, 0))
    entry.compress_type = ZIP_DEFLATED
    return entry


def sheet(content):
    return f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}">{content}</worksheet>'


def rels(items):
    return f'<Relationships xmlns="{PKG}">' + "".join(
        f'<Relationship Id="{key}" Type="{kind}" Target={quoteattr(target)}{mode}/>'
        for key, kind, target, mode in items
    ) + "</Relationships>"


def rel(key, kind, target, external=False):
    return key, REL + "/" + kind, target, ' TargetMode="External"' if external else ""


def inline(address, text):
    return f'<c r="{address}" t="inlineStr"><is><t>{escape(text)}</t></is></c>'


def write_sample(path, rows=36, *, restricted=False, extras=False, date1904=False, edits=None):
    macro = path.suffix.casefold() == ".xlsm"
    sheets = [("Örnek Plan", "data.xml", "visible"), ("Other's Inputs", "inputs.xml", "visible")]
    if restricted:
        sheets += [(PERSON[:31], "hidden.xml", "veryHidden"), ("Locked Fiction", "locked.xml", "visible")]
    parts = {}
    parts["_rels/.rels"] = rels([rel("rOffice", "officeDocument", "book/audit.xml")])
    workbook_rels = [rel(f"rSheet{i}", "worksheet", "../sheets/" + name)
                     for i, (_, name, _) in enumerate(sheets, 1)]
    workbook_rels += [
        rel("rStyles", "styles", "settings.xml"), rel("rShared", "sharedStrings", "../resources/strings.xml"),
    ]
    overrides = {"book/audit.xml": "application/vnd.ms-excel.sheet.macroEnabled.main+xml" if macro
                 else MIME + "sheet.main+xml", "book/settings.xml": MIME + "styles+xml",
                 "resources/strings.xml": MIME + "sharedStrings+xml", "tables/summary.xml": MIME + "table+xml"}
    for _, name, _ in sheets:
        overrides["sheets/" + name] = MIME + "worksheet+xml"
    workbook_items = "".join(
        f'<sheet name={quoteattr(label)} sheetId="{i}" state="{state}" r:id="rSheet{i}"/>'
        for i, (label, _, state) in enumerate(sheets, 1)
    )
    parts["book/audit.xml"] = (
        f'<workbook xmlns="{MAIN}" xmlns:r="{REL}"><workbookPr date1904="{int(date1904)}"/>'
        f'<sheets>{workbook_items}</sheets><definedNames><definedName name="Budget_Ref">'
        "&apos;Örnek Plan&apos;!$B$2</definedName>"
        f'<definedName name="{SECRET_ID}" hidden="1">&apos;Other&apos;&apos;s Inputs&apos;!$A$1</definedName>'
        "</definedNames></workbook>"
    )
    parts["book/settings.xml"] = (
        f'<styleSheet xmlns="{MAIN}"><numFmts count="1"><numFmt numFmtId="164" formatCode="000000"/></numFmts>'
        '<fonts count="1"><font/></fonts><fills count="2"><fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill></fills><borders count="1"><border/></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="4"><xf numFmtId="0"/><xf numFmtId="9" applyNumberFormat="1"/>'
        '<xf numFmtId="14" applyNumberFormat="1"/><xf numFmtId="164" applyNumberFormat="1"/></cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'
    )
    parts["resources/strings.xml"] = (
        f'<sst xmlns="{MAIN}" count="{rows}" uniqueCount="2"><si><r><t>ELCANARY_</t></r>'
        '<r><t>SHARED_NAME</t></r></si><si><t>Ürün</t></si></sst>'
    )
    parts["sheets/_rels/data.xml.rels"] = rels([rel("rTable", "table", "../tables/summary.xml")])
    table_attributes = ' tableType="queryTable" connectionId="1"' if extras else ""
    parts["tables/summary.xml"] = (
        f'<table xmlns="{MAIN}" id="1" name="SyntheticTable" displayName="SyntheticTable" '
        f'ref="A1:G{rows+1}" totalsRowShown="0"{table_attributes}><autoFilter ref="A1:G{rows+1}"/>'
        f'<tableColumns count="{len(HEADER)}">'
        + "".join(f'<tableColumn id="{i}" name={quoteattr(name)}/>' for i, name in enumerate(HEADER, 1))
        + "</tableColumns></table>"
    )
    parts["sheets/inputs.xml"] = sheet(
        '<dimension ref="A1:C4"/><sheetData><row r="1"><c r="A1"><v>3</v></c>'
        '<c r="B1"><f>C1</f><v>8</v></c><c r="C1"><f>B1</f><v>8</v></c></row>'
        f'<row r="2">{inline("A2", "")}<c r="B2" t="e"><v>#DIV/0!</v></c></row>'
        f'<row r="4">{inline("A4", INJECTION)}{inline("C4", FAKE_PATH)}</row>'
        "</sheetData><mergeCells count=\"1\"><mergeCell ref=\"D4:E4\"/></mergeCells>"
    )
    if restricted:
        parts["sheets/hidden.xml"] = sheet(f'<sheetData><row r="1">{inline("A1", PERSON)}</row></sheetData>')
        parts["sheets/locked.xml"] = sheet(
            '<sheetData><row r="1"><c r="A1"><f>NOW()</f></c></row></sheetData>'
            '<sheetProtection sheet="1" password="ABCD"/>'
        )
    if extras:
        workbook_rels += [
            rel("rConnection", "connections", "links.xml"),
            rel("rOutside", "externalLink", "../refs/ref.xml"),
            rel("rMapped", "customXml", "../customXml/item1.xml"),
        ]
        overrides.update({"book/links.xml": MIME + "connections+xml",
                          "refs/ref.xml": MIME + "externalLink+xml",
                          "book/customData/item1.data": "application/vnd.ms-excel.customData+data",
                          "book/model/item.data": "application/vnd.ms-excel.model+data"})
        parts["book/links.xml"] = (
            f'<connections xmlns="{MAIN}"><connection id="1" name="{PERSON}" type="5">'
            f'<dbPr connection="Server=ELCANARY;PWD={SQL_SECRET}" commandType="2" '
            f'command="SELECT SUM(Amount) FROM T JOIN U ON T.K=U.K WHERE T.X=\'{SQL_SECRET}\' GROUP BY T.K"/>'
            '</connection></connections>'
        )
        parts["refs/ref.xml"] = f'<externalLink xmlns="{MAIN}" xmlns:r="{REL}"><externalBook r:id="out"/></externalLink>'
        parts["refs/_rels/ref.xml.rels"] = rels([rel("out", "externalLinkPath", FAKE_PATH, True)])
        parts["book/customData/item1.data"] = b"SYNTHETIC Power Query marker"
        parts["book/model/item.data"] = b"SYNTHETIC model marker"
        parts["customXml/item1.xml"] = '<DataMashup xmlns="http://schemas.microsoft.com/DataMashup">U1lOVEhFVElD</DataMashup>'
    if macro:
        part = "book/macros.bin"
        workbook_rels.append(("rCode", "http://schemas.microsoft.com/office/2006/relationships/vbaProject",
                              "macros.bin", ""))
        overrides[part] = "application/vnd.ms-office.vbaProject"
        parts[part] = VBA_SECRET.encode()
    parts["book/_rels/audit.xml.rels"] = rels(workbook_rels)
    parts["[Content_Types].xml"] = (
        f'<Types xmlns="{CT}"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        + "".join(f'<Override PartName="/{name}" ContentType="{kind}"/>' for name, kind in overrides.items())
        + "</Types>"
    )
    for name, edit in (edits or {}).items():
        parts[name] = edit(parts[name]) if callable(edit) else edit
    with path.open("xb") as raw, ZipFile(raw, "w") as package:
        for name, content in parts.items():
            package.writestr(info(name), content.encode() if isinstance(content, str) else content)
        with package.open(info("sheets/data.xml"), "w") as data:
            def emit(line):
                data.write(line.encode("utf-8"))
            emit(f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}"><dimension ref="A1:A1"/><sheetData>')
            emit('<row r="1">' + ''.join(inline(chr(65+i)+"1", h) for i, h in enumerate(HEADER)) + '</row>')
            for row in range(2, rows+2):
                amount = 1000 + ((row * 179) ^ (row >> 2)) % 100_003
                if row == 2:
                    f = f'<f t="shared" si="0" ref="F2:F{min(rows+1, 4)}">A2-$B2+\'Other\'\'s Inputs\'!$A$1</f>'
                elif row <= 4:
                    f = '<f t="shared" si="0"/>'
                else:
                    f = f"<f>A{row}-B{row}</f>"
                special = ('<c r="H2"><f>IF(1,&quot;C99&quot;,INDIRECT(&quot;D4&quot;))</f></c>'
                           '<c r="J2"><f>SUM(A:A,1:1)</f></c>'
                           '<c r="L2"><f>[1]Sheet1!A1</f></c>'
                           '<c r="M2"><f>SUM(SyntheticTable[Actual])</f></c>') if row == 2 else ''
                emit(f'<row r="{row}"><c r="A{row}"><v>{amount}.125</v></c><c r="B{row}"><v>{row*13}</v></c>'
                     f'<c r="C{row}" s="3"><v>{row}</v></c><c r="D{row}" s="1"><v>0.125</v></c>'
                     f'<c r="E{row}" s="2"><v>{45_000+row%180}</v></c><c r="F{row}">{f}<v>{amount-row*13}</v></c>'
                     f'<c r="G{row}" t="s"><v>{row % 2}</v></c>{special}</row>')
            emit('</sheetData><conditionalFormatting sqref="A2">'
                 '<cfRule type="cellIs" priority="1" operator="greaterThan"><formula>0</formula></cfRule>'
                 '</conditionalFormatting><dataValidations count="1"><dataValidation type="whole" '
                 'operator="greaterThan" sqref="B2"><formula1>0</formula1></dataValidation></dataValidations>'
                 '<tableParts count="1"><tablePart r:id="rTable"/></tableParts></worksheet>')


def write_architecture_sample(path, *, formula_cells=False, private_cells=False, overlap=False):
    """Synthetic typed regions, scoped names, repeated keys and late worksheet blocks."""
    from datetime import datetime
    from io import BytesIO
    import re
    from openpyxl import Workbook
    from openpyxl.workbook.defined_name import DefinedName
    from openpyxl.worksheet.table import Table
    from openpyxl.utils.datetime import CALENDAR_MAC_1904

    book = Workbook()
    book.epoch = CALENDAR_MAC_1904
    orders = book.active
    orders.title = "<SYNTH_Orders>"
    products = book.create_sheet("SYNTH Products")
    repeat = book.create_sheet("SYNTH Orders II")
    layout = book.create_sheet("SYNTH Layout")
    types = book.create_sheet("SYNTH Types")
    formulas = book.create_sheet("SYNTH Formulas")
    categories = ("SYNTH INTERNAL ALPHA", "SYNTH INTERNAL BETA", "SYNTH INTERNAL GAMMA")

    def table(sheet, name, ref):
        sheet.add_table(Table(displayName=name, ref=ref))

    for x, start in ((orders, 1), (repeat, 101)):
        x.append(("Product ID", "Product Category", "Amount", "Order ID"))
        for i in range(36):
            x.append((f"P{i % 12:03}", categories[(i % 12)//4], 1001+i*3, f"O{start+i:04}"))
        table(x, "OrdersTable" if x is orders else "SecondOrdersTable", "A1:D37")
    products.append(("Product ID", "Product Category", "Name"))
    for i in range(12):
        products.append((f"P{i:03}", categories[i//4], f"SYNTH product {i}"))
    table(products, "ProductsTable", "A1:C13")

    for col, label in ((1, "Budget"), (2, "Period ID"), (4, "GrossWrittenPremium"),
                       (5, "Ledger ID"), (8, "Brut Üretim"), (9, "Carrier ID")):
        layout.cell(40, col, label)
    for i in range(42, 54):
        # Row 41 bridges the header and body in the finished fixture.
        for col in (1, 2, 4, 5, 8, 9):
            layout.cell(i-1, col, (i*17+col) if col in (1, 4, 8) else f"S{i:03}")
    layout["A53"] = "Subtotal"
    layout["B53"] = 999
    layout["A70"], layout["B70"] = "Net Earned Premium EUR", "Month ID"
    for i in range(71, 83):
        layout.cell(i, 1, i*13)
        layout.cell(i, 2, f"M{i}")

    types.append(("Text ID", "Amount", "Temporal Date", "Boolean", "Error", "Empty", "Text"))
    types.append(("000012", 12.125, datetime(2025, 1, 1), True, "#DIV/0!", "", "SYNTH Çağrı Ω"))
    types["C2"].number_format = "mm-dd-yy"
    types["B4"] = 0
    types["F4"] = ""
    types["G4"] = "SYNTH Çift"
    types["G5"] = "SYNTH Çift"
    table(types, "TypesTable", "A1:G5")

    book.defined_names.add(DefinedName("Baseline", attr_text="'<SYNTH_Orders>'!$C$2"))
    formulas.defined_names.add(DefinedName("LocalAmount", attr_text="'SYNTH Orders II'!$C$2"))
    for row, formula in enumerate((
        "=Baseline+LocalAmount", "=SUM(OrdersTable[Amount])", '=IF(TRUE(),1,"A1")',
        "=INDIRECT(\"A1\")", "=SUM('<SYNTH_Orders>:SYNTH Products'!A1)", "=A1#",
        "='[external.xlsx]Book'!A1",
    ), 1):
        formulas.cell(row, 1, formula)
    if formula_cells:
        orders["C2"] = "=Baseline+10"
    if private_cells:
        secret = book.create_sheet("SYNTH_DISABLED_CANARY")
        secret["A1"] = PERSON
        secret.sheet_state = "veryHidden"
        layout.row_dimensions[60].hidden = True
        layout["A60"] = SECRET_ID
        layout.column_dimensions["K"].hidden = True
        layout["K45"] = "SYNTH_HIDDEN_VALUE"
    if overlap:
        table(products, "OverlapTable", "B1:C13")

    raw = BytesIO()
    book.save(raw)
    book.close()
    with ZipFile(raw) as archive, path.open("xb") as destination, ZipFile(destination, "w") as out:
        for part in archive.namelist():
            content = archive.read(part)
            if part == "docProps/core.xml":
                content = re.sub(rb"(<dcterms:(?:created|modified)[^>]*>)[^<]*",
                                 rb"\g<1>2025-01-01T00:00:00Z", content)
            if part == "xl/worksheets/sheet5.xml":
                content = content.replace(b"<v>12.125</v>", b"<v>0012.1250000000000000012300</v>")
                # Source fixture distinguishes a present empty string from an absent cell.
                for coordinate in (b"F2", b"F4"):
                    tag = b'<c r="' + coordinate + b'" t="inlineStr"'
                    for empty in (b" />", b"/>", b"></c>"):
                        content = content.replace(tag + empty, tag + b"><is><t/></is></c>")
                content = content.replace(b'<c r="B4" t="n"><v>0</v></c>', b'<c r="B4" t="n"><v>0</v></c><c r="C4" t="n"/>')
            out.writestr(info(part), content)


def main():
    parser = argparse.ArgumentParser(description="Deterministik sentetik ExcelLens örneği üret")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--rows", default=36, type=int)
    parser.add_argument("--name", default="Sentetik Bütçe.xlsx")
    parser.add_argument("--restricted-fixture", action="store_true")
    parser.add_argument("--extra-components", action="store_true")
    parser.add_argument("--architecture-fixture", action="store_true",
                        help="Ayrı tablolar ve düzen örnekleri içeren sentetik V2 .xlsx üret")
    args = parser.parse_args()
    if not 1 <= args.rows <= 1_048_575:
        parser.error("Satır sayısı 1–1.048.575 olmalı.")
    name = Path(args.name)
    if name.name != args.name or name.suffix.lower() not in (".xlsx", ".xlsm") or ":" in args.name:
        parser.error("Basit bir .xlsx veya .xlsm dosya adı gerekli.")
    if not args.output.is_dir():
        parser.error("Mevcut, onaylı bir çıktı dizini gerekli.")
    try:
        if args.architecture_fixture:
            if name.suffix.lower() != ".xlsx":
                parser.error("V2 sentetik örnek .xlsx olmalı.")
            write_architecture_sample(args.output / name, private_cells=args.restricted_fixture)
        else:
            write_sample(args.output / name, args.rows, restricted=args.restricted_fixture,
                         extras=args.extra_components)
    except FileExistsError:
        parser.exit(5, "Sentetik dosya zaten var.\n")
    except OSError:
        parser.exit(5, "Sentetik dosya oluşturulamadı.\n")
    print("Sentetik çalışma kitabı oluşturuldu.")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    main()
