"""Deterministic synthetic end-to-end R02 test fixtures: Insurance (A), Large Relational 120K+ (B), Adversarial (C)."""
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile
from xml.sax.saxutils import escape, quoteattr

from examples.generate_samples import CT, MAIN, MIME, PKG, REL, info, inline, rel, rels

DRAW_NS = "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
C_NS = "http://schemas.openxmlformats.org/drawingml/2006/chart"


def write_fixture_a_insurance(path: Path) -> None:
    """Fixture A: Complex multi-sheet insurance workbook (10 sheets, multi-region, pivots w/ shared cache, matrix, manual block)."""
    parts: dict[str, bytes | str] = {}

    sheets_meta = [
        ("Home", "visible"),
        ("Parameters", "visible"),
        ("Products_Partners", "visible"),
        ("Policy_Production", "visible"),
        ("Claims", "visible"),
        ("Monthly_Matrix", "visible"),
        ("Calculations", "visible"),
        ("Pivot_Report", "visible"),
        ("Dashboard", "visible"),
        ("Draft_Scratch", "visible"),
    ]

    wb_sheets_xml = "".join(
        f'<sheet name={quoteattr(nm)} sheetId="{i}" state="{st}" r:id="rS{i}"/>'
        for i, (nm, st) in enumerate(sheets_meta, 1)
    )
    parts["xl/workbook.xml"] = (
        f'<workbook xmlns="{MAIN}" xmlns:r="{REL}">'
        f'<workbookPr date1904="0"/>'
        f'<sheets>{wb_sheets_xml}</sheets>'
        f'<definedNames>'
        f'<definedName name="BaseTaxRate">Parameters!$B$2</definedName>'
        f'</definedNames>'
        f'<pivotCaches><pivotCache cacheId="1" r:id="rPC1"/></pivotCaches>'
        f'</workbook>'
    )
    parts["_rels/.rels"] = rels([rel("rWb", "officeDocument", "xl/workbook.xml")])

    wb_rels = [rel(f"rS{i}", "worksheet", f"worksheets/sheet{i}.xml") for i in range(1, len(sheets_meta) + 1)]
    wb_rels.extend([
        rel("rSt", "styles", "styles.xml"),
        rel("rPC1", "pivotCacheDefinition", "pivotCache/pivotCacheDefinition1.xml"),
    ])
    parts["xl/_rels/workbook.xml.rels"] = rels(wb_rels)

    parts["xl/styles.xml"] = (
        f'<styleSheet xmlns="{MAIN}">'
        f'<numFmts count="2">'
        f'<numFmt numFmtId="164" formatCode="0.00"/>'
        f'<numFmt numFmtId="165" formatCode="&quot;€&quot;#,##0.00"/>'
        f'</numFmts>'
        f'<cellXfs count="4">'
        f'<xf numFmtId="0"/><xf numFmtId="9"/><xf numFmtId="14"/><xf numFmtId="164"/>'
        f'</cellXfs></styleSheet>'
    )

    # Sheet 1: Home (navigation + hyperlinks + drawing button macro ref)
    parts["xl/worksheets/sheet1.xml"] = (
        f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}"><sheetData>'
        f'<row r="1">{inline("A1", "Insurance Workbook Home Index")}</row>'
        f'<row r="2">{inline("A2", "Go to Policy Production")}{inline("B2", "Portal Docs")}</row>'
        f'</sheetData>'
        f'<hyperlinks>'
        f'<hyperlink ref="A2" location="Policy_Production!A1"/>'
        f'<hyperlink ref="B2" r:id="rH1"/>'
        f'</hyperlinks>'
        f'<drawing r:id="rD1"/>'
        f'</worksheet>'
    )
    parts["xl/worksheets/_rels/sheet1.xml.rels"] = rels([
        rel("rH1", "hyperlink", "https://example.invalid/docs", external=True),
        rel("rD1", "drawing", "../drawings/drawing1.xml"),
    ])
    parts["xl/drawings/drawing1.xml"] = (
        f'<xdr:wsDr xmlns:xdr="{DRAW_NS}" xmlns:a="{A_NS}">'
        f'<xdr:twoCellAnchor><xdr:sp macro="RefreshAllBtn"><xdr:nvSpPr><xdr:cNvPr id="1" name="RefreshBtn"/></xdr:nvSpPr></xdr:sp></xdr:twoCellAnchor>'
        f'</xdr:wsDr>'
    )

    # Sheet 2: Parameters (2-column headerless parameter KV block < 10 rows)
    parts["xl/worksheets/sheet2.xml"] = (
        f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}"><sheetData>'
        f'<row r="2">{inline("A2", "TaxRate")}<c r="B2" s="1"><v>0.18</v></c></row>'
        f'<row r="3">{inline("A3", "CommissionCap")}<c r="B3" s="1"><v>0.25</v></c></row>'
        f'<row r="4">{inline("A4", "AuditYear")}<c r="B4"><v>2025</v></c></row>'
        f'<row r="5">{inline("A5", "BaseCurrency")}{inline("B5", "EUR")}</row>'
        f'</sheetData></worksheet>'
    )

    # Sheet 3: Products_Partners (2 side-by-side Excel tables + small 4-row Reference table at row 22)
    s3_rows = [
        f'<row r="1">'
        f'{inline("A1", "Product_ID")}{inline("B1", "Line_Of_Business")}{inline("C1", "Product_Name")}'
        f'{inline("E1", "Partner_ID")}{inline("F1", "Partner_Region")}{inline("G1", "Partner_Name")}'
        f'</row>'
    ]
    for i in range(2, 16):
        pid = f"PRD-{i-1:03}"
        lob = ("Motor", "Property", "Health")[i % 3]
        ptn = f"PTN-{(i % 5) + 1:02}" if i <= 6 else f"PTN-{i-1:02}"
        reg = ("West", "Central", "East")[i % 3]
        s3_rows.append(
            f'<row r="{i}">'
            f'{inline(f"A{i}", pid)}{inline(f"B{i}", lob)}{inline(f"C{i}", f"Product {i-1}")}'
            f'{inline(f"E{i}", f"PTN-{i-1:02}")}{inline(f"F{i}", reg)}{inline(f"G{i}", f"Broker {i-1}")}'
            f'</row>'
        )
    s3_rows.append(f'<row r="22">{inline("A22", "Status_Code")}{inline("B22", "Status_Label")}</row>')
    for idx_st, (sc, sl) in enumerate((("ACT", "Active"), ("EXP", "Expired"), ("CXL", "Cancelled"), ("PND", "Pending")), 23):
        s3_rows.append(f'<row r="{idx_st}">{inline(f"A{idx_st}", sc)}{inline(f"B{idx_st}", sl)}</row>')

    parts["xl/worksheets/sheet3.xml"] = (
        f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}"><sheetData>{"".join(s3_rows)}</sheetData>'
        f'<tableParts count="3"><tablePart r:id="rT1"/><tablePart r:id="rT2"/><tablePart r:id="rT3"/></tableParts></worksheet>'
    )
    parts["xl/worksheets/_rels/sheet3.xml.rels"] = rels([
        rel("rT1", "table", "../tables/table1.xml"),
        rel("rT2", "table", "../tables/table2.xml"),
        rel("rT3", "table", "../tables/table3.xml"),
    ])
    parts["xl/tables/table1.xml"] = (
        f'<table xmlns="{MAIN}" id="1" name="ProductsTable" displayName="ProductsTable" ref="A1:C15">'
        f'<tableColumns count="3"><tableColumn id="1" name="Product_ID"/><tableColumn id="2" name="Line_Of_Business"/><tableColumn id="3" name="Product_Name"/></tableColumns></table>'
    )
    parts["xl/tables/table2.xml"] = (
        f'<table xmlns="{MAIN}" id="2" name="PartnersTable" displayName="PartnersTable" ref="E1:G15">'
        f'<tableColumns count="3"><tableColumn id="1" name="Partner_ID"/><tableColumn id="2" name="Partner_Region"/><tableColumn id="3" name="Partner_Name"/></tableColumns></table>'
    )
    parts["xl/tables/table3.xml"] = (
        f'<table xmlns="{MAIN}" id="3" name="RefStatusTable" displayName="RefStatusTable" ref="A22:B26">'
        f'<tableColumns count="2"><tableColumn id="1" name="Status_Code"/><tableColumn id="2" name="Status_Label"/></tableColumns></table>'
    )

    # Sheet 4: Policy_Production (40 rows, FK to Products, Partners, RefStatus)
    s4_rows = [
        f'<row r="1">'
        f'{inline("A1", "Policy_ID")}{inline("B1", "Product_ID")}{inline("C1", "Partner_ID")}'
        f'{inline("D1", "Status_Code")}{inline("E1", "Written_Premium")}{inline("F1", "Effective_Date")}'
        f'</row>'
    ]
    statuses = ("ACT", "EXP", "CXL", "PND")
    for r in range(2, 42):
        idx = r - 1
        s4_rows.append(
            f'<row r="{r}">'
            f'{inline(f"A{r}", f"POL-{idx:05}")}'
            f'{inline(f"B{r}", f"PRD-{(idx % 14) + 1:03}")}'
            f'{inline(f"C{r}", f"PTN-{(idx % 14) + 1:02}")}'
            f'{inline(f"D{r}", statuses[idx % 4])}'
            f'<c r="E{r}" s="3"><v>{1000 + idx * 25}.50</v></c>'
            f'<c r="F{r}" s="2"><v>{45658 + idx}</v></c>'
            f'</row>'
        )
    parts["xl/worksheets/sheet4.xml"] = (
        f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}"><sheetData>{"".join(s4_rows)}</sheetData>'
        f'<tableParts count="1"><tablePart r:id="rT4"/></tableParts></worksheet>'
    )
    parts["xl/worksheets/_rels/sheet4.xml.rels"] = rels([rel("rT4", "table", "../tables/table4.xml")])
    parts["xl/tables/table4.xml"] = (
        f'<table xmlns="{MAIN}" id="4" name="PolicyTable" displayName="PolicyTable" ref="A1:F41">'
        f'<tableColumns count="6">'
        f'<tableColumn id="1" name="Policy_ID"/><tableColumn id="2" name="Product_ID"/>'
        f'<tableColumn id="3" name="Partner_ID"/><tableColumn id="4" name="Status_Code"/>'
        f'<tableColumn id="5" name="Written_Premium"/><tableColumn id="6" name="Effective_Date"/>'
        f'</tableColumns></table>'
    )

    # Sheet 5: Claims (starts row 5, sparse note column, Subtotal footer, plus manual-override target H35:J40)
    s5_rows = [
        f'<row r="5">{inline("A5", "Claim_ID")}{inline("B5", "Policy_ID")}{inline("C5", "Paid_Amount")}{inline("D5", "Reserve_Note")}</row>'
    ]
    for i in range(6, 26):
        note_cell = inline(f"D{i}", f"Note {i}") if i % 4 == 0 else ""
        s5_rows.append(
            f'<row r="{i}">'
            f'{inline(f"A{i}", f"CLM-{i-5:04}")}'
            f'{inline(f"B{i}", f"POL-{(i % 20) + 1:05}")}'
            f'<c r="C{i}" s="3"><v>{250 + (i - 5) * 10}.00</v></c>'
            f'{note_cell}'
            f'</row>'
        )
    s5_rows.append(f'<row r="26">{inline("A26", "Subtotal")}<c r="C26"><v>9999.00</v></c></row>')
    # Undiscovered late data block without obvious header -> ideal target for Manual Override
    for r in range(35, 41):
        s5_rows.append(
            f'<row r="{r}">{inline(f"H{r}", f"ADJ-{r}")}<c r="I{r}"><v>{r * 5}</v></c>{inline(f"J{r}", "OK")}</row>'
        )
    parts["xl/worksheets/sheet5.xml"] = f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}"><sheetData>{"".join(s5_rows)}</sheetData></worksheet>'

    # Sheet 6: Monthly_Matrix (wide monthly matrix Jan..Jun -> unpivot)
    months = ("Jan", "Feb", "Mar", "Apr", "May", "Jun")
    s6_rows = [
        f'<row r="1">{inline("A1", "LOB_Code")}{inline("B1", "Branch_Name")}'
        + "".join(inline(f"{chr(67 + i)}1", m) for i, m in enumerate(months))
        + "</row>"
    ]
    for r in range(2, 16):
        s6_rows.append(
            f'<row r="{r}">{inline(f"A{r}", f"LOB-{r-1:02}")}{inline(f"B{r}", f"Branch {r-1}")}'
            + "".join(f'<c r="{chr(67 + i)}{r}" s="3"><v>{100 + r * 5 + i}.25</v></c>' for i in range(6))
            + "</row>"
        )
    parts["xl/worksheets/sheet6.xml"] = (
        f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}"><sheetData>{"".join(s6_rows)}</sheetData>'
        f'<tableParts count="1"><tablePart r:id="rT5"/></tableParts></worksheet>'
    )
    parts["xl/worksheets/_rels/sheet6.xml.rels"] = rels([rel("rT5", "table", "../tables/table5.xml")])
    parts["xl/tables/table5.xml"] = (
        f'<table xmlns="{MAIN}" id="5" name="MonthlyMatrixTable" displayName="MonthlyMatrixTable" ref="A1:H15">'
        f'<tableColumns count="8"><tableColumn id="1" name="LOB_Code"/><tableColumn id="2" name="Branch_Name"/>'
        + "".join(f'<tableColumn id="{i+3}" name="{m}"/>' for i, m in enumerate(months))
        + "</tableColumns></table>"
    )

    # Sheet 7: Calculations (multi-row header + formulas referencing PolicyTable, named range, volatile TODAY())
    s7_rows = [
        f'<row r="1">{inline("A1", "Metric_Name")}{inline("B1", "Premium_Amount")}{inline("C1", "Tax_Amount")}</row>',
        f'<row r="2">{inline("A2", "Category")}{inline("B2", "EUR")}{inline("C2", "EUR")}</row>',
    ]
    for r in range(3, 15):
        s7_rows.append(
            f'<row r="{r}">'
            f'{inline(f"A{r}", f"Cohort {r-2}")}'
            f'<c r="B{r}"><f>Policy_Production!E{r}</f><v>{1000 + (r-2)*25}.5</v></c>'
            f'<c r="C{r}"><f>B{r}*BaseTaxRate</f><v>200</v></c>'
            f'</row>'
        )
    s7_rows.append(f'<row r="16">{inline("A16", "RunDate")}<c r="B16"><f>TODAY()</f><v>45658</v></c></row>')
    s7_rows.append(f'<row r="17">{inline("A17", "TotalPrem")}<c r="B17"><f>SUM(PolicyTable[Written_Premium])</f><v>60500</v></c></row>')
    parts["xl/worksheets/sheet7.xml"] = f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}"><sheetData>{"".join(s7_rows)}</sheetData></worksheet>'

    # Sheet 8: Pivot_Report (2 pivotTables sharing 1 cacheId="1" pointing to Policy_Production)
    parts["xl/worksheets/sheet8.xml"] = (
        f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}"><sheetData>'
        f'<row r="1">{inline("A1", "Pivot Production Summary")}</row>'
        f'</sheetData><pivotTableParts count="2"><pivotTablePart r:id="rPv1"/><pivotTablePart r:id="rPv2"/></pivotTableParts></worksheet>'
    )
    parts["xl/worksheets/_rels/sheet8.xml.rels"] = rels([
        rel("rPv1", "pivotTable", "../pivotTables/pivotTable1.xml"),
        rel("rPv2", "pivotTable", "../pivotTables/pivotTable2.xml"),
    ])
    parts["xl/pivotTables/pivotTable1.xml"] = (
        f'<pivotTableDefinition xmlns="{MAIN}" name="PivotByProduct" cacheId="1"><location ref="A3:D18"/></pivotTableDefinition>'
    )
    parts["xl/pivotTables/pivotTable2.xml"] = (
        f'<pivotTableDefinition xmlns="{MAIN}" name="PivotByPartner" cacheId="1"><location ref="F3:I18"/></pivotTableDefinition>'
    )
    parts["xl/pivotCache/pivotCacheDefinition1.xml"] = (
        f'<pivotCacheDefinition xmlns="{MAIN}" recordCount="40">'
        f'<cacheSource type="worksheet"><worksheetSource sheet="Policy_Production" ref="A1:F41"/></cacheSource>'
        f'</pivotCacheDefinition>'
    )
    parts["xl/pivotCache/_rels/pivotCacheDefinition1.xml.rels"] = rels([
        rel("rPCR1", "pivotCacheRecords", "pivotCacheRecords1.xml")
    ])
    # Deliberate canary inside pivotCacheRecords1.xml that must NEVER be opened or leaked!
    parts["xl/pivotCache/pivotCacheRecords1.xml"] = (
        f'<pivotCacheRecords xmlns="{MAIN}"><r><s v="ELCANARY_PIVOT_RECORD_SECRET"/></r></pivotCacheRecords>'
    )

    # Sheet 9: Dashboard (chart drawing + KPI links to Calculations)
    parts["xl/worksheets/sheet9.xml"] = (
        f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}"><sheetData>'
        f'<row r="1">{inline("A1", "Executive Insurance Dashboard")}</row>'
        f'<row r="2">{inline("A2", "Total GWP")}<c r="B2"><f>Calculations!B17</f><v>60500</v></c></row>'
        f'</sheetData><drawing r:id="rD2"/></worksheet>'
    )
    parts["xl/worksheets/_rels/sheet9.xml.rels"] = rels([rel("rD2", "drawing", "../drawings/drawing2.xml")])
    parts["xl/drawings/drawing2.xml"] = (
        f'<xdr:wsDr xmlns:xdr="{DRAW_NS}" xmlns:c="{C_NS}" xmlns:r="{REL}">'
        f'<xdr:twoCellAnchor><xdr:graphicFrame><a:graphic xmlns:a="{A_NS}"><a:graphicData><c:chart r:id="rCh1"/></a:graphicData></a:graphic></xdr:graphicFrame></xdr:twoCellAnchor>'
        f'</xdr:wsDr>'
    )
    parts["xl/drawings/_rels/drawing2.xml.rels"] = rels([rel("rCh1", "chart", "../charts/chart1.xml")])
    parts["xl/charts/chart1.xml"] = (
        f'<c:chartSpace xmlns:c="{C_NS}" xmlns:a="{A_NS}"><c:chart><c:title><c:tx><c:rich><a:p><a:r><a:t>Written Premium Trend</a:t></a:r></a:p></c:rich></c:tx></c:title></c:chart></c:chartSpace>'
    )

    # Sheet 10: Draft_Scratch (isolated notes, must be draft_candidate & safe_to_delete=False)
    parts["xl/worksheets/sheet10.xml"] = (
        f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}"><sheetData>'
        f'<row r="1">{inline("A1", "Draft sandbox notes for 2025 planning review")}</row>'
        f'<row r="3">{inline("A3", "Do not remove without owner signoff")}</row>'
        f'</sheetData></worksheet>'
    )

    overrides = {
        "xl/workbook.xml": MIME + "sheet.main+xml",
        "xl/styles.xml": MIME + "styles+xml",
        "xl/pivotCache/pivotCacheDefinition1.xml": MIME + "pivotCacheDefinition+xml",
        "xl/pivotCache/pivotCacheRecords1.xml": MIME + "pivotCacheRecords+xml",
        "xl/pivotTables/pivotTable1.xml": MIME + "pivotTable+xml",
        "xl/pivotTables/pivotTable2.xml": MIME + "pivotTable+xml",
        "xl/charts/chart1.xml": "application/vnd.openxmlformats-officedocument.drawingml.chart+xml",
        "xl/drawings/drawing1.xml": "application/vnd.openxmlformats-officedocument.drawing+xml",
        "xl/drawings/drawing2.xml": "application/vnd.openxmlformats-officedocument.drawing+xml",
    }
    for i in range(1, len(sheets_meta) + 1):
        overrides[f"xl/worksheets/sheet{i}.xml"] = MIME + "worksheet+xml"
    for ti in range(1, 6):
        overrides[f"xl/tables/table{ti}.xml"] = MIME + "table+xml"

    parts["[Content_Types].xml"] = (
        f'<Types xmlns="{CT}">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        + "".join(f'<Override PartName="/{k}" ContentType="{v}"/>' for k, v in overrides.items())
        + "</Types>"
    )

    with path.open("xb") as raw, ZipFile(raw, "w", compression=ZIP_DEFLATED) as zf:
        for k, v in parts.items():
            zf.writestr(info(k), v.encode("utf-8") if isinstance(v, str) else v)


def write_fixture_b_large_relational(
    path: Path,
    *,
    n_fact: int = 120_000,
    n_customers: int = 5_000,
    n_products: int = 500,
) -> None:
    """Fixture B: Streaming 120,000+ fact rows + 5,000 dims + composite PK/FK + orphans + FD conflicts."""
    with path.open("xb") as raw, ZipFile(raw, "w", compression=ZIP_DEFLATED) as zf:
        zf.writestr(info("_rels/.rels"), rels([rel("rWb", "officeDocument", "xl/workbook.xml")]))
        zf.writestr(
            info("xl/workbook.xml"),
            f'<workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets>'
            f'<sheet name="Customers" sheetId="1" r:id="rS1"/>'
            f'<sheet name="Products" sheetId="2" r:id="rS2"/>'
            f'<sheet name="Transactions" sheetId="3" r:id="rS3"/>'
            f'</sheets></workbook>',
        )
        zf.writestr(
            info("xl/_rels/workbook.xml.rels"),
            rels([
                rel("rS1", "worksheet", "worksheets/sheet1.xml"),
                rel("rS2", "worksheet", "worksheets/sheet2.xml"),
                rel("rS3", "worksheet", "worksheets/sheet3.xml"),
                rel("rSt", "styles", "styles.xml"),
            ]),
        )
        zf.writestr(
            info("xl/styles.xml"),
            f'<styleSheet xmlns="{MAIN}"><numFmts count="1"><numFmt numFmtId="164" formatCode="0.0000"/></numFmts>'
            f'<cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="164"/></cellXfs></styleSheet>',
        )

        # Sheet 1: Customers (5,000 rows)
        zf.writestr(info("xl/worksheets/_rels/sheet1.xml.rels"), rels([rel("rT1", "table", "../tables/table1.xml")]))
        with zf.open(info("xl/worksheets/sheet1.xml"), "w", force_zip64=True) as fh:
            fh.write(f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}"><sheetData>'.encode())
            fh.write(f'<row r="1">{inline("A1", "Customer_ID")}{inline("B1", "Segment")}{inline("C1", "Country")}</row>'.encode())
            chunk = []
            segs = ("Retail", "Commercial", "Enterprise")
            ctrs = ("TR", "DE", "GB", "FR")
            for i in range(n_customers):
                r = i + 2
                chunk.append(
                    f'<row r="{r}">{inline(f"A{r}", f"CUST-{i:05}")}{inline(f"B{r}", segs[i % 3])}{inline(f"C{r}", ctrs[i % 4])}</row>'
                )
                if len(chunk) >= 1000:
                    fh.write("".join(chunk).encode())
                    chunk.clear()
            if chunk:
                fh.write("".join(chunk).encode())
            fh.write(b'</sheetData><tableParts count="1"><tablePart r:id="rT1"/></tableParts></worksheet>')
        zf.writestr(
            info("xl/tables/table1.xml"),
            f'<table xmlns="{MAIN}" id="1" name="CustomersTable" displayName="CustomersTable" ref="A1:C{n_customers+1}">'
            f'<tableColumns count="3"><tableColumn id="1" name="Customer_ID"/><tableColumn id="2" name="Segment"/><tableColumn id="3" name="Country"/></tableColumns></table>',
        )

        # Sheet 2: Products (500 rows, Composite PK Category_ID + SKU_Code)
        zf.writestr(info("xl/worksheets/_rels/sheet2.xml.rels"), rels([rel("rT2", "table", "../tables/table2.xml")]))
        with zf.open(info("xl/worksheets/sheet2.xml"), "w", force_zip64=True) as fh:
            fh.write(f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}"><sheetData>'.encode())
            fh.write(f'<row r="1">{inline("A1", "Category_ID")}{inline("B1", "SKU_Code")}{inline("C1", "Unit_Price")}</row>'.encode())
            chunk = []
            for i in range(n_products):
                r = i + 2
                cat = f"CAT-{i // 50:02}"
                sku = f"SKU-{i % 50:03}"
                chunk.append(f'<row r="{r}">{inline(f"A{r}", cat)}{inline(f"B{r}", sku)}<c r="C{r}" s="1"><v>{10 + i}.2500</v></c></row>')
            fh.write("".join(chunk).encode())
            fh.write(b'</sheetData><tableParts count="1"><tablePart r:id="rT2"/></tableParts></worksheet>')
        zf.writestr(
            info("xl/tables/table2.xml"),
            f'<table xmlns="{MAIN}" id="2" name="ProductsTable" displayName="ProductsTable" ref="A1:C{n_products+1}">'
            f'<tableColumns count="3"><tableColumn id="1" name="Category_ID"/><tableColumn id="2" name="SKU_Code"/><tableColumn id="3" name="Unit_Price"/></tableColumns></table>',
        )

        # Sheet 3: Transactions (120,000 rows: Txn_ID PK, Customer_ID orphan-injected FK, Valid_Cust_ID clean FK, Composite FK, Dup_Biz_ID non-unique, Branch_ID -> Region_Name FD conflict, exact Amount)
        zf.writestr(info("xl/worksheets/_rels/sheet3.xml.rels"), rels([rel("rT3", "table", "../tables/table3.xml")]))
        with zf.open(info("xl/worksheets/sheet3.xml"), "w", force_zip64=True) as fh:
            fh.write(f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}"><sheetData>'.encode())
            fh.write(
                (
                    f'<row r="1">'
                    f'{inline("A1", "Txn_ID")}{inline("B1", "Customer_ID")}{inline("C1", "Valid_Customer_ID")}'
                    f'{inline("D1", "Category_ID")}{inline("E1", "SKU_Code")}{inline("F1", "Dup_Business_ID")}'
                    f'{inline("G1", "Branch_ID")}{inline("H1", "Branch_Region")}{inline("I1", "Amount")}'
                    f'</row>'
                ).encode()
            )
            chunk = []
            for i in range(n_fact):
                r = i + 2
                c_valid = f"CUST-{i % n_customers:05}"
                c_fk = f"ORPHAN-{i}" if i >= n_fact - 5 else c_valid
                p_idx = i % n_products
                cat = f"CAT-{p_idx // 50:02}"
                sku = f"SKU-{p_idx % 50:03}"
                dup_id = f"BIZ-{i // 3:06}"
                br_id = f"BR-{i % 10:02}"
                # Inject FD violation on BR-00
                br_reg = ("ALT-REGION" if i == 100 else "MAIN-REGION") if br_id == "BR-00" else f"REG-{i % 10:02}"
                chunk.append(
                    f'<row r="{r}">'
                    f'<c r="A{r}" t="inlineStr"><is><t>TXN-{i:06}</t></is></c>'
                    f'<c r="B{r}" t="inlineStr"><is><t>{c_fk}</t></is></c>'
                    f'<c r="C{r}" t="inlineStr"><is><t>{c_valid}</t></is></c>'
                    f'<c r="D{r}" t="inlineStr"><is><t>{cat}</t></is></c>'
                    f'<c r="E{r}" t="inlineStr"><is><t>{sku}</t></is></c>'
                    f'<c r="F{r}" t="inlineStr"><is><t>{dup_id}</t></is></c>'
                    f'<c r="G{r}" t="inlineStr"><is><t>{br_id}</t></is></c>'
                    f'<c r="H{r}" t="inlineStr"><is><t>{br_reg}</t></is></c>'
                    f'<c r="I{r}" s="1"><v>10.1250</v></c>'
                    f'</row>'
                )
                if len(chunk) >= 2000:
                    fh.write("".join(chunk).encode())
                    chunk.clear()
            if chunk:
                fh.write("".join(chunk).encode())
            fh.write(b'</sheetData><tableParts count="1"><tablePart r:id="rT3"/></tableParts></worksheet>')
        zf.writestr(
            info("xl/tables/table3.xml"),
            f'<table xmlns="{MAIN}" id="3" name="TransactionsTable" displayName="TransactionsTable" ref="A1:I{n_fact+1}">'
            f'<tableColumns count="9">'
            f'<tableColumn id="1" name="Txn_ID"/><tableColumn id="2" name="Customer_ID"/>'
            f'<tableColumn id="3" name="Valid_Customer_ID"/><tableColumn id="4" name="Category_ID"/>'
            f'<tableColumn id="5" name="SKU_Code"/><tableColumn id="6" name="Dup_Business_ID"/>'
            f'<tableColumn id="7" name="Branch_ID"/><tableColumn id="8" name="Branch_Region"/><tableColumn id="9" name="Amount"/>'
            f'</tableColumns></table>',
        )
        zf.writestr(
            info("[Content_Types].xml"),
            f'<Types xmlns="{CT}">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            f'<Override PartName="/xl/workbook.xml" ContentType="{MIME}sheet.main+xml"/>'
            f'<Override PartName="/xl/styles.xml" ContentType="{MIME}styles+xml"/>'
            f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{MIME}worksheet+xml"/>'
            f'<Override PartName="/xl/worksheets/sheet2.xml" ContentType="{MIME}worksheet+xml"/>'
            f'<Override PartName="/xl/worksheets/sheet3.xml" ContentType="{MIME}worksheet+xml"/>'
            f'<Override PartName="/xl/tables/table1.xml" ContentType="{MIME}table+xml"/>'
            f'<Override PartName="/xl/tables/table2.xml" ContentType="{MIME}table+xml"/>'
            f'<Override PartName="/xl/tables/table3.xml" ContentType="{MIME}table+xml"/>'
            '</Types>',
        )


def write_fixture_c_adversarial(path: Path) -> None:
    """Fixture C: Hidden/protected scope, restricted SST canaries, invalid/uncached formulas, SQL/formula strings, precision decimals, malformed drawing."""
    sst = [
        "CleanLabel",
        "ELCANARY_RESTRICTED_SST_INDEX1",
        "ItemRow",
        "'; DROP TABLE extracted; --",
        "=cmd|' /C calc'!A0",
    ]
    rows_s1 = [
        f'<row r="1">{inline("A1", "Row_ID")}{inline("B1", "HiddenCol")}{inline("C1", "Payload_Text")}{inline("D1", "Amount_USD")}</row>',
        f'<row r="2">{inline("A2", "Category")}{inline("B2", "HiddenUnit")}{inline("C2", "SafeText")}{inline("D2", "USD")}</row>',
    ]
    for r in range(3, 15):
        if r == 10:
            rows_s1.append(
                f'<row r="10" hidden="1">{inline("A10", "ELCANARY_HIDDEN_ROW")}<c r="B10" t="s"><v>1</v></c>{inline("C10", "SECRET_ROW")}<c r="D10"><v>999</v></c></row>'
            )
        else:
            sst_idx = 3 if r % 2 == 0 else 4
            val_dec = "0012.1250000000000000012300" if r == 3 else f"{r}.50"
            rows_s1.append(
                f'<row r="{r}">{inline(f"A{r}", f"R{r:02}")}<c r="B{r}" t="s"><v>1</v></c>'
                f'<c r="C{r}" t="s"><v>{sst_idx}</v></c><c r="D{r}"><v>{val_dec}</v></c></row>'
            )
    # Row 20: clean standalone region away from hidden row 10 & hidden col B, columns E..G
    rows_s1.append(f'<row r="20">{inline("E20", "Safe_ID")}{inline("F20", "Amount_EUR")}{inline("G20", "Check_Formula")}</row>')
    for r in range(21, 33):
        f_xml = "<f>1/0</f>" if r == 21 else ("<f>BADSYNTAX((</f>" if r == 22 else "<f>INDIRECT(\"A1\")</f><v>10</v>")
        rows_s1.append(
            f'<row r="{r}">{inline(f"E{r}", f"SAFE-{r}")}<c r="F{r}"><v>{r * 2}.25</v></c><c r="G{r}">{f_xml}</c></row>'
        )

    sheet1 = (
        f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}">'
        f'<cols><col min="2" max="2" hidden="1"/></cols>'
        f'<sheetData>{"".join(rows_s1)}</sheetData>'
        f'<drawing r:id="rBadDraw"/>'
        f'<tableParts count="1"><tablePart r:id="rT1"/></tableParts>'
        f'</worksheet>'
    )
    parts: dict[str, bytes | str] = {
        "_rels/.rels": rels([rel("rWb", "officeDocument", "xl/workbook.xml")]),
        "xl/workbook.xml": (
            f'<workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets>'
            f'<sheet name="MainAdv" sheetId="1" r:id="rS1"/>'
            f'<sheet name="ELCANARY_HIDDEN" sheetId="2" state="hidden" r:id="rS2"/>'
            f'<sheet name="ELCANARY_VHIDDEN" sheetId="3" state="veryHidden" r:id="rS3"/>'
            f'<sheet name="ProtectedSheet" sheetId="4" r:id="rS4"/>'
            f'</sheets><definedNames>'
            f'<definedName name="SecretHiddenName">ELCANARY_VHIDDEN!$A$1</definedName>'
            f'</definedNames></workbook>'
        ),
        "xl/_rels/workbook.xml.rels": rels([
            rel("rS1", "worksheet", "worksheets/sheet1.xml"),
            rel("rS2", "worksheet", "worksheets/sheet2.xml"),
            rel("rS3", "worksheet", "worksheets/sheet3.xml"),
            rel("rS4", "worksheet", "worksheets/sheet4.xml"),
            rel("rSt", "styles", "styles.xml"),
            rel("rSst", "sharedStrings", "sharedStrings.xml"),
            rel("rExt", "externalLink", "externalLinks/externalLink1.xml"),
        ]),
        "xl/styles.xml": f'<styleSheet xmlns="{MAIN}"><cellXfs count="1"><xf numFmtId="0"/></cellXfs></styleSheet>',
        "xl/sharedStrings.xml": (
            f'<sst xmlns="{MAIN}" count="{len(sst)}" uniqueCount="{len(sst)}">'
            + "".join(f"<si><t>{escape(s)}</t></si>" for s in sst)
            + "</sst>"
        ),
        "xl/worksheets/sheet1.xml": sheet1,
        "xl/worksheets/_rels/sheet1.xml.rels": rels([
            rel("rT1", "table", "../tables/table1.xml"),
            rel("rBadDraw", "drawing", "../drawings/bad_drawing.xml"),
        ]),
        "xl/tables/table1.xml": (
            f'<table xmlns="{MAIN}" id="1" name="TaintedAdvTable" displayName="TaintedAdvTable" ref="A1:D14">'
            f'<tableColumns count="4"><tableColumn id="1" name="Row_ID"/><tableColumn id="2" name="HiddenCol"/>'
            f'<tableColumn id="3" name="Payload_Text"/><tableColumn id="4" name="Amount_USD"/></tableColumns></table>'
        ),
        "xl/drawings/bad_drawing.xml": b"<xdr:wsDr><unclosed_tag",
        "xl/worksheets/sheet2.xml": f'<worksheet xmlns="{MAIN}"><sheetData><row r="1">{inline("A1", "ELCANARY_SHEET2")}</row></sheetData></worksheet>',
        "xl/worksheets/sheet3.xml": f'<worksheet xmlns="{MAIN}"><sheetData><row r="1">{inline("A1", "ELCANARY_SHEET3")}</row></sheetData></worksheet>',
        "xl/worksheets/sheet4.xml": (
            f'<worksheet xmlns="{MAIN}"><sheetProtection sheet="1" password="FFFF"/>'
            f'<sheetData><row r="1">{inline("A1", "ELCANARY_PROTECTED")}</row></sheetData></worksheet>'
        ),
        "xl/externalLinks/externalLink1.xml": f'<externalLink xmlns="{MAIN}" xmlns:r="{REL}"><externalBook r:id="out"/></externalLink>',
        "xl/externalLinks/_rels/externalLink1.xml.rels": rels([rel("out", "externalLinkPath", r"C:\ELCANARY_EXT\bad.xlsx", external=True)]),
        "[Content_Types].xml": (
            f'<Types xmlns="{CT}">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            f'<Override PartName="/xl/workbook.xml" ContentType="{MIME}sheet.main+xml"/>'
            f'<Override PartName="/xl/styles.xml" ContentType="{MIME}styles+xml"/>'
            f'<Override PartName="/xl/sharedStrings.xml" ContentType="{MIME}sharedStrings+xml"/>'
            f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{MIME}worksheet+xml"/>'
            f'<Override PartName="/xl/worksheets/sheet2.xml" ContentType="{MIME}worksheet+xml"/>'
            f'<Override PartName="/xl/worksheets/sheet3.xml" ContentType="{MIME}worksheet+xml"/>'
            f'<Override PartName="/xl/worksheets/sheet4.xml" ContentType="{MIME}worksheet+xml"/>'
            f'<Override PartName="/xl/tables/table1.xml" ContentType="{MIME}table+xml"/>'
            f'<Override PartName="/xl/externalLinks/externalLink1.xml" ContentType="{MIME}externalLink+xml"/>'
            '</Types>'
        ),
    }
    with path.open("xb") as raw, ZipFile(raw, "w", compression=ZIP_DEFLATED) as zf:
        for k, v in parts.items():
            zf.writestr(info(k), v.encode("utf-8") if isinstance(v, str) else v)
