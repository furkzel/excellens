"""Build the synthetic packages described by native/vectors/v1.json, byte for byte repeatably."""
import io
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

VECTORS = Path(__file__).resolve().parents[2] / "native" / "vectors" / "v1.json"
MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml."


def cases():
    return json.loads(VECTORS.read_text(encoding="utf-8"))["cases"]


def build(case):
    overrides = {"xl/workbook.xml": "sheet.main+xml"}
    rels, sheets, parts = [], [], {}
    for index, sheet in enumerate(case["sheets"], 1):
        part = f"xl/worksheets/sheet{index}.xml"
        overrides[part] = "worksheet+xml"
        rels.append((f"rId{index}", "worksheet", f"worksheets/sheet{index}.xml"))
        sheets.append(f'<sheet name="{sheet["name"]}" sheetId="{index}" state="{sheet.get("state", "visible")}" r:id="rId{index}"/>')
        parts[part] = f'<worksheet xmlns="{MAIN}">{sheet["xml"]}</worksheet>'
    for key, name, root, kind in (("shared_strings", "sharedStrings", "sst", "sharedStrings+xml"),
                                  ("styles", "styles", "styleSheet", "styles+xml")):
        if key in case:
            part = f"xl/{name}.xml"
            overrides[part] = kind
            rels.append((f"r{name}", name, f"{name}.xml"))
            parts[part] = f'<{root} xmlns="{MAIN}">{case[key]}</{root}>'
    parts["xl/workbook.xml"] = (f'<workbook xmlns="{MAIN}" xmlns:r="{REL}">{case.get("workbook_extra", "")}'
                                f'<sheets>{"".join(sheets)}</sheets></workbook>')
    parts["xl/_rels/workbook.xml.rels"] = _relationships(rels)
    parts["_rels/.rels"] = _relationships([("rId1", "officeDocument", "xl/workbook.xml")])
    parts["[Content_Types].xml"] = (
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        + "".join(f'<Override PartName="/{part}" ContentType="{TYPE}{kind}"/>' for part, kind in overrides.items())
        + "</Types>")
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name in sorted(parts):
            info = ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            archive.writestr(info, parts[name].encode("utf-8"))
    return buffer.getvalue()


def _relationships(items):
    return (f'<Relationships xmlns="{PKG}">'
            + "".join(f'<Relationship Id="{key}" Type="{REL}/{kind}" Target="{target}"/>' for key, kind, target in items)
            + "</Relationships>")
