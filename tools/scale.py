"""Generate and measure real compressed multi-sheet synthetic XLSX at explicit bounded scales."""
import argparse
import json
from pathlib import Path
from random import Random
from shutil import disk_usage
from tempfile import TemporaryDirectory
from time import perf_counter
from zipfile import ZIP_DEFLATED, ZipFile

from examples.generate_samples import CT, MAIN, MIME, REL, info, inline, rel, rels
from src.analyzer import analyze
from src.exporter import extract, seal
from src.models import Limits, Policy
from src.reporter import publish
from src.security import digest, local_path, resource_headroom
from tools.measure import working_set

WIDE_COLUMNS = (
    "Record ID", "Account ID", "Order Date", "Region", "Product Code", "Currency", "Volume",
    "Amount", "Rate", "Budget", "External ID", "Sales Channel", "Requested Qty", "Cost",
    "Assumption", "Benchmark", "Invoice ID", "Segment", "Recovered", "Receivable",
    "Coverage Rate", "Plan", "Policy ID", "Division", "Net Cost", "Gross Amount",
    "Operations Count", "Projected Volume", "Reference ID", "Status", "Paid", "Variance",
)


def excel_col(index):
    result = ""
    while index:
        index, char = divmod(index - 1, 26)
        result = chr(65 + char) + result
    return result


def dir_bytes(path):
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def write_scale(path, target_bytes, workload="raw", max_seconds=600, max_rows_per_sheet=450_000, max_sheets=4):
    """Stream multi-sheet genuine compressed XLSX strictly within Excel row/column limits."""
    start = perf_counter()
    random = Random(1729)
    columns = WIDE_COLUMNS if workload != "wide" else WIDE_COLUMNS + tuple(
        "Secondary " + field for field in WIDE_COLUMNS
    )
    addresses = [excel_col(i) for i in range(1, len(columns) + 1)]
    sheet_rows = []
    total_rows = 0
    total_formulas = 0
    with path.open("xb") as raw, ZipFile(raw, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr(info("_rels/.rels"), rels([rel("Office", "officeDocument", "xl/workbook.xml")]))
        archive.writestr(info("xl/styles.xml"), f'<styleSheet xmlns="{MAIN}"><cellXfs count="3">'
                         '<xf numFmtId="0"/><xf numFmtId="9"/><xf numFmtId="14"/></cellXfs></styleSheet>')
        archive.writestr(info("xl/sharedStrings.xml"), f'<sst xmlns="{MAIN}">' +
                         "".join(f"<si><t>Synthetic category {index:04}</t></si>" for index in range(512)) +
                         "</sst>")

        sheet_idx = 0
        while raw.tell() < target_bytes and sheet_idx < max_sheets:
            sheet_idx += 1
            part = f"xl/worksheets/sheet{sheet_idx}.xml"
            tbl_part = f"xl/tables/table{sheet_idx}.xml"
            archive.writestr(info(f"xl/worksheets/_rels/sheet{sheet_idx}.xml.rels"),
                             rels([rel("T1", "table", f"../tables/table{sheet_idx}.xml")]))
            rows_written = 0
            with archive.open(info(part), "w", force_zip64=True) as data:
                data.write(f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}"><sheetData><row r="1">'.encode())
                data.write(("".join(inline(col + "1", label) for col, label in zip(addresses, columns, strict=True))
                            + "</row>").encode())
                last_row = 1
                for row in range(2, min(max_rows_per_sheet + 2, 1_048_577)):
                    cells = [f'<row r="{row}">']
                    for index, col in enumerate(addresses):
                        address = f"{col}{row}"
                        kind = index % 6
                        draw = random.getrandbits(64)
                        if workload == "formula" and index >= 4 and index % 5 == 4:
                            cells.append(f'<c r="{address}"><f>SUM({addresses[index-2]}{row}:'
                                         f'{addresses[index-1]}{row})</f><v>{draw % 104729}</v></c>')
                            total_formulas += 1
                        elif kind == 0:
                            cells.append(inline(address, f"R{sheet_idx}-{row:07}-{draw:016x}"))
                        elif kind == 2:
                            cells.append(f'<c r="{address}" s="2"><v>{42000 + draw % 6000}</v></c>')
                        elif kind == 3:
                            cells.append(f'<c r="{address}" t="s"><v>{draw % 512}</v></c>')
                        else:
                            cells.append(f'<c r="{address}" s="{int(kind == 5)}"><v>'
                                         f'{draw % 10_000_000}.{(draw >> 20) % 10000:04}</v></c>')
                    cells.append("</row>")
                    data.write("".join(cells).encode())
                    last_row = row
                    rows_written += 1
                    if row % 512 == 0:
                        if raw.tell() >= target_bytes:
                            break
                        if perf_counter() - start > max_seconds:
                            raise TimeoutError("Synthetic generation time limit")
                data.write(b'</sheetData><tableParts count="1"><tablePart r:id="T1"/></tableParts></worksheet>')
            table_range = f"A1:{addresses[-1]}{last_row}"
            archive.writestr(info(tbl_part), f'<table xmlns="{MAIN}" id="{sheet_idx}" '
                             f'name="ActivityTable{sheet_idx}" displayName="ActivityTable{sheet_idx}" '
                             f'ref="{table_range}"><tableColumns count="{len(columns)}">'
                             + "".join(f'<tableColumn id="{idx}" name="{header}"/>'
                                       for idx, header in enumerate(columns, 1))
                             + "</tableColumns></table>")
            sheet_rows.append((sheet_idx, rows_written))
            total_rows += rows_written

        # Add a small summary formula sheet referencing sheet1
        formula_sheet_idx = sheet_idx + 1
        archive.writestr(
            info(f"xl/worksheets/sheet{formula_sheet_idx}.xml"),
            f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}"><sheetData>'
            f'<row r="1">{inline("A1", "Metric")}{inline("B1", "Value")}</row>'
            f'<row r="2">{inline("A2", "Sheet1_Row2_Amount")}'
            f'<c r="B2"><f>\'Activity {1}\'!H2</f><v>0</v></c></row>'
            f'<row r="3">{inline("A3", "Sheet1_Row2_Budget")}'
            f'<c r="B3"><f>\'Activity {1}\'!J2</f><v>0</v></c></row>'
            f'</sheetData></worksheet>',
        )
        total_formulas += 2

        wb_sheets = "".join(
            f'<sheet name="Activity {idx}" sheetId="{idx}" r:id="S{idx}"/>'
            for idx, _ in sheet_rows
        ) + f'<sheet name="FormulaSummary" sheetId="{formula_sheet_idx}" r:id="S{formula_sheet_idx}"/>'
        archive.writestr(info("xl/workbook.xml"), f'<workbook xmlns="{MAIN}" xmlns:r="{REL}">'
                         f'<sheets>{wb_sheets}</sheets></workbook>')
        wb_rels = [rel(f"S{idx}", "worksheet", f"worksheets/sheet{idx}.xml") for idx, _ in sheet_rows]
        wb_rels.append(rel(f"S{formula_sheet_idx}", "worksheet", f"worksheets/sheet{formula_sheet_idx}.xml"))
        wb_rels.extend([
            rel("Strings", "sharedStrings", "sharedStrings.xml"),
            rel("Styles", "styles", "styles.xml"),
        ])
        archive.writestr(info("xl/_rels/workbook.xml.rels"), rels(wb_rels))
        entries = {
            "xl/workbook.xml": "sheet.main",
            "xl/sharedStrings.xml": "sharedStrings",
            "xl/styles.xml": "styles",
            f"xl/worksheets/sheet{formula_sheet_idx}.xml": "worksheet",
        }
        for idx, _ in sheet_rows:
            entries[f"xl/worksheets/sheet{idx}.xml"] = "worksheet"
            entries[f"xl/tables/table{idx}.xml"] = "table"
        archive.writestr(info("[Content_Types].xml"), f'<Types xmlns="{CT}">' + "".join(
            f'<Override PartName="/{name}" ContentType="{MIME}{kind}+xml"/>'
            for name, kind in entries.items()) + "</Types>")
    return total_rows, len(columns), len(sheet_rows) + 1, total_formulas


def benchmark(source, mode, report_out=None, format_kind="html", engine="auto", export_duckdb=False):
    limits = Limits.for_profile("large")
    start = perf_counter()
    report_bytes = 0
    export_dir_bytes = 0
    policy = Policy(mode, resource_profile="large", engine=engine)
    with source.open("rb") as stream:
        from contextlib import ExitStack
        before = digest(stream, limits.archive_bytes)
        after_first = perf_counter()
        with ExitStack() as stack:
            staging_session = None
            if engine != "legacy" and mode in ("architecture", "export"):
                from src.v2.staging import AuthorizedStagingSession, StagingConfig

                st_cfg = StagingConfig(
                    memory_budget_bytes=512 * 1024 * 1024,
                    disk_budget_bytes=limits.export_bytes if mode == "export" else limits.disk_bytes,
                    threads=4,
                    allow_temp_storage=(mode == "export" and report_out is not None),
                    temp_root=report_out if mode == "export" else None,
                    allow_persistent_export=(mode == "export"),
                )
                staging_session = stack.enter_context(
                    AuthorizedStagingSession(
                        st_cfg,
                        source_sha256=before.hex(),
                        allow_canonical_cache=(mode == "export" and report_out is not None),
                        limits=limits,
                    )
                )
                policy = Policy(mode, resource_profile="large", engine=engine, staging_session=staging_session)
            result = analyze(stream, policy, limits)
            after_scan = perf_counter()

            def verify():
                stream.seek(0)
                if digest(stream, limits.archive_bytes) != before:
                    raise ValueError("Synthetic source mutated")

            if report_out is not None:
                formats = ("html", "xlsx") if format_kind == "both" else (format_kind,)
                if mode == "export":
                    def prepare(st):
                        if engine == "legacy" and not export_duckdb:
                            return extract(st, stream, policy, limits, result, before.hex(), [], None, True)
                        from src.v2.exporter import extract_v2
                        return extract_v2(
                            st, stream, policy, limits, result, before.hex(), [], None, True,
                            export_duckdb=export_duckdb,
                            staging_session=staging_session,
                        )

                    target = publish(
                        report_out, result, formats, "en", verify,
                        prepare=prepare,
                        seal=lambda st: seal(st, before.hex(), limits.export_bytes),
                    )
                else:
                    target = publish(report_out, result, formats, "en", verify)
                export_dir_bytes = dir_bytes(target)
                report_bytes = sum(p.stat().st_size for p in target.glob("report.*"))
            else:
                verify()
    finish = perf_counter()
    summary = {metric.label: metric.value for section in ("Summary", "Audit Limits", "Formulas")
               for metric in result.rows.get(section, ())}
    return {
        "mode": mode,
        "engine": engine,
        "row_count": summary.get("scanned_rows"),
        "cell_count": summary.get("scanned_cells"),
        "formula_count": summary.get("formulas"),
        "scratch_bytes": summary.get("scratch_bytes"),
        "compressed_bytes": summary.get("archive_bytes"),
        "expanded_bytes": summary.get("expanded_bytes"),
        "xml_read_bytes": summary.get("read_bytes"),
        "report_bytes": report_bytes,
        "output_dir_bytes": export_dir_bytes,
        "wall_seconds": round(finish - start, 6),
        "first_hash_seconds": round(after_first - start, 6),
        "analysis_seconds": round(after_scan - after_first, 6),
        "publish_and_verify_seconds": round(finish - after_scan, 6),
        "peak_working_set_bytes": working_set(),
        "partial": sorted(result.partial),
        "sha256": before.hex(),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--target-bytes", type=int)
    parser.add_argument("--target-mib", type=int, choices=(10, 50, 100, 500))
    parser.add_argument("--workload", choices=("wide", "formula", "raw"), default="raw")
    parser.add_argument("--mode", nargs="+", choices=("metadata", "structure", "profile", "architecture", "export"),
                        default=("metadata", "structure"))
    parser.add_argument("--publish", action="store_true", help="Include HTML/XLSX report publish & export artifacts")
    parser.add_argument("--engine", choices=("auto", "v2", "legacy"), default="auto")
    parser.add_argument("--export-duckdb", action="store_true")
    parser.add_argument("--max-gen-seconds", type=int, default=600)
    parser.add_argument("--existing", type=Path, help="Benchmark an existing synthetic XLSX file")
    parser.add_argument("--generate-to", type=Path, help="Generate synthetic XLSX to this path and exit")
    args = parser.parse_args()
    local_path(args.output)
    resource_headroom(args.output, "large")
    goal = args.target_bytes or (args.target_mib * 1024**2 if args.target_mib else 10 * 1024**2)
    if args.existing is not None:
        local_path(args.existing)
        with TemporaryDirectory(dir=args.output, prefix=".scale-out-") as out_root:
            out_root_path = Path(out_root)
            for mode in args.mode:
                out_dir = None
                if args.publish or mode == "export":
                    out_dir = out_root_path / f"out_{mode}"
                    out_dir.mkdir()
                print(json.dumps(benchmark(args.existing, mode, report_out=out_dir,
                                           engine=args.engine, export_duckdb=args.export_duckdb)), flush=True)
        return
    if args.generate_to is not None:
        local_path(args.generate_to)
        if disk_usage(args.output).free < max(4 * goal, 2 * 1024**3):
            parser.error("Insufficient disk space")
        start = perf_counter()
        rows, columns, sheets, formulas = write_scale(args.generate_to, goal, args.workload,
                                                      max_seconds=args.max_gen_seconds)
        actual_bytes = args.generate_to.stat().st_size
        print(json.dumps({
            "target_bytes": goal, "workload": args.workload, "sheets": sheets, "body_rows": rows,
            "columns": columns, "generated_formulas": formulas,
            "generation_seconds": round(perf_counter() - start, 6),
            "actual_compressed_bytes": actual_bytes,
        }), flush=True)
        if actual_bytes < goal:
            raise ValueError(f"Target compressed size {goal} was not reached (got {actual_bytes})")
        return
    if disk_usage(args.output).free < max(4 * goal, 2 * 1024**3):
        parser.error("Insufficient disk space")
    with TemporaryDirectory(dir=args.output, prefix=".scale-") as directory:
        dir_path = Path(directory)
        start = perf_counter()
        source = dir_path / "synthetic.xlsx"
        rows, columns, sheets, formulas = write_scale(source, goal, args.workload, max_seconds=args.max_gen_seconds)
        actual_bytes = source.stat().st_size
        print(json.dumps({
            "target_bytes": goal, "workload": args.workload, "sheets": sheets, "body_rows": rows,
            "columns": columns, "generated_formulas": formulas,
            "generation_seconds": round(perf_counter() - start, 6),
            "actual_compressed_bytes": actual_bytes,
        }), flush=True)
        if actual_bytes < goal:
            raise ValueError(f"Target compressed size {goal} was not reached (got {actual_bytes})")
        for mode in args.mode:
            out_dir = None
            if args.publish or mode == "export":
                out_dir = dir_path / f"out_{mode}"
                out_dir.mkdir()
            print(json.dumps(benchmark(source, mode, report_out=out_dir,
                                       engine=args.engine, export_duckdb=args.export_duckdb)), flush=True)


if __name__ == "__main__":
    main()
