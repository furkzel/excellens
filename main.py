"""ExcelLens local workbook audit entry point."""
import argparse
from dataclasses import replace
import json
from pathlib import Path
import stat
import struct
import sys
from zipfile import BadZipFile
from zlib import error as CompressionError

from check_environment import check, configure_stdio
from src.analyzer import analyze
from src.models import Limits, Policy
from src.reporter import publish, xlsx_available
from src.security import AuditError, digest, local_path, resource_headroom
from src.exporter import REGION_ID, extract, json_file, plan_document, read_lexicon, seal

MODES = ("metadata", "structure", "profile", "architecture", "export")
V2_TEXT = {
    "tr": {
        "resource_profile": "Kaynak bütçesi profili", "report_policy": "Raporda ad gösterme politikası",
        "allow_internal": "İzinli kaynak adlarının kurum içi raporda gösterilmesini açıkça onayla",
        "allow_export": "Ham canonical verinin bu onaylı yerel dizine yazılmasını açıkça onayla",
        "allow_formulas": "Formül ve önbelleği çalıştırılamaz veri olarak saklamaya izin ver",
        "analytical_sql": "Seçili canonical veriden analitik SQLite projeksiyonu (analytics/) üret",
        "emit_plan": "Architecture analizinden model_plan.json üret", "plan": "Açıkça onaylanmış model planı",
        "region": "Bir export bölgesi seç (ör. S001/T001). Tekrarlanabilir",
        "terminology": "Yerel terminoloji JSON dosyası",
        "internal_permission": "Internal rapor için ayrı ad gösterme onayı gerekli.",
        "export_permission": "Export için ayrı ham veri yazma onayı gerekli.",
        "formula_export_permission": "Seçili bölge formül içeriyor. Pasif formül verisi izni gerekli.",
        "invalid_terminology": "Terminoloji dosyasının şeması veya yolu geçersiz.",
        "invalid_plan": "Model planı okunamadı veya plan şeması geçersiz.",
        "stale_plan": "Model planının kaynak SHA-256 değeri güncel kaynakla eşleşmedi.",
        "invalid_plan_mapping": "Planın kaynak bölgesi veya kolon eşleştirmesi uyuşmuyor.",
        "invalid_plan_operation": "Plan işlemi izinli ve kanıtlı işlem listesinde bulunmuyor.",
        "plan_approval": "Model planı ve uygulanacak işlem açıkça onaylanmalı.",
        "conflicting_operations": "Aynı kaynak bölge için birbiriyle çakışan işlemler seçildi.",
        "incomplete_export": "Seçilen bölge için tam, izinli ve çakışmasız kapsam doğrulanamadı.",
        "unresolved_export_value": "Bir kaynak hücre türü canonical temsil için çözümlenemedi.",
        "export_row_budget": "Export satır bütçesi aşıldı.",
        "export_row_mismatch": "Canonical satır karşılaştırması başarısız.",
        "export_storage": "Export için disk alanı, yazma izni veya dosya bütçesi yetersiz.",
        "lossless_join": "Birleşim kaynak satırlarını ve tekrarlarını birebir korumadı.",
        "resource_headroom": "Seçilen büyük kaynak profili için yerel boş alan veya bellek yetersiz.",
        "export_stage": "Canonical satırlar yazılıyor ve kaynakla yeniden karşılaştırılıyor.",
        "prompt_policy": "Rapor politikası redacted/internal [redacted]",
        "prompt_internal": "İzinli adları yerel rapora yazmayı onaylamak için INTERNAL yazın",
        "prompt_export": "İzinli ham veriyi yerel dizine yazmayı onaylamak için EXPORT yazın",
        "allow_visible_shared_strings": "Gizli/korumalı alanlar varken yalnızca görünür korumasız hücrelerin referans verdiği ortak metinleri kapsamla",
        "gui": "Modern masaüstü grafik arayüzünü başlat",
        "cli": "Etkileşimli terminal sihirbazını zorla",
    },
    "en": {
        "resource_profile": "Resource budget profile", "report_policy": "Report name-disclosure policy",
        "allow_internal": "Explicitly authorize source names in internal reports",
        "allow_export": "Explicitly authorize writing raw canonical values to the local output",
        "allow_formulas": "Permit storing passive formula and cache text",
        "analytical_sql": "Emit a queryable analytical SQLite projection (analytics/) alongside canonical export",
        "emit_plan": "Write model_plan.json with architecture", "plan": "Explicitly approved architecture plan",
        "region": "Select an export region, e.g. S001/T001. Repeatable",
        "terminology": "Local terminology JSON file",
        "internal_permission": "Internal reports require separate name-disclosure authorization.",
        "export_permission": "Export requires explicit authorization to write raw values.",
        "formula_export_permission": "A selected region contains formulas. Passive formula authorization is required.",
        "invalid_terminology": "Invalid terminology path or schema.",
        "invalid_plan": "The model plan could not be read or its schema is invalid.",
        "stale_plan": "The plan source SHA-256 differs from the current source.",
        "invalid_plan_mapping": "The plan region or column mapping does not match the source.",
        "invalid_plan_operation": "The plan operation is outside the verified proposal list.",
        "plan_approval": "Approve the model plan and the operation to apply.",
        "conflicting_operations": "Two approved operations touch the same source region.",
        "incomplete_export": "Complete, authorized and non-overlapping scope could not be verified.",
        "unresolved_export_value": "An unresolved source cell type prevented canonical export.",
        "export_row_budget": "The export row budget was exceeded.",
        "export_row_mismatch": "Canonical row comparison failed.",
        "export_storage": "Export disk space, permissions or size budget are insufficient.",
        "lossless_join": "The join failed row identity or multiplicity comparison.",
        "resource_headroom": "Available local disk space or memory is insufficient for the large profile.",
        "export_stage": "Writing canonical rows and comparing them with the source.",
        "prompt_policy": "Report policy redacted/internal [redacted]",
        "prompt_internal": "Type INTERNAL to authorize local source names",
        "prompt_export": "Type EXPORT to authorize writing raw canonical data locally",
        "allow_visible_shared_strings": "Scope sharedStrings to indices referenced only by visible unprotected cells when hidden/protected areas exist",
        "gui": "Launch the offline desktop GUI",
        "cli": "Force the interactive terminal prompt",
    },
}

TEXT = {
    "tr": {
        "description": "ExcelLens çevrimdışı çalışma kitabı denetimi",
        "input": "Yerel .xlsx veya .xlsm dosyası", "mode": "Kurum izniniz kapsamındaki analiz seviyesi",
        "format": "Rapor biçimi", "output": "Kurumca onaylanmış mevcut lokal çıktı dizini",
        "lang": "Ekran ve rapor dili", "check": "Çevrimdışı ortam denetimi",
        "temp": "Profilde çıktı dizininde sınırlı geçici ortak metin indeksi kullanımına izin ver",
        "cells": "En fazla taranacak hücre sayısı (1–20.000.000)",
        "expanded": "Beyan edilen açılmış ZIP toplamı için MiB sınırı (1–4096)",
        "ratio": "Tek ZIP girişinde sıkıştırma oranı sınırı (1–1000)",
        "arguments": "Geçersiz seçenek. --help ile desteklenen seçenekleri görüntüleyin.",
        "prompt_input": "Kaynak .xlsx/.xlsm yolu", "prompt_mode": "İzinli analiz (metadata/structure/profile)",
        "prompt_format": "Rapor biçimi (html/xlsx/both)", "prompt_output": "Onaylı mevcut lokal çıktı dizini",
        "prompt_check": "Ortamı denetlemek için 2, kitap analizi için Enter",
        "start": "Kaynak salt okunur açıldı. Ön bütünlük denetimi ve analiz başlıyor.",
        "stage": "Analiz tamamlandı. Raporlar hazırlanıyor, ardından kaynak yeniden doğrulanacak.",
        "done": "Yayımlanan rapor dizini", "partial_result": "Kısmi sonuç. Ayrıntılar Denetim Sınırları bölümünde.",
        "source_suffix": "Kaynak biçimi desteklenmiyor. .xlsx veya .xlsm seçin.",
        "source_unavailable": "Kaynak normal bir dosya olarak açılamadı.",
        "output_required": "--output için mevcut ve onaylı lokal dizin gerekli.",
        "temp_policy": "Geçici veri izni yalnızca profile modunda kullanılabilir.",
        "integrity": "Kaynak analiz sırasında değişti veya yeniden okunamadı. Rapor yayımlanmadı.",
        "interrupted": "İşlem kullanıcı tarafından kesildi.",
        "bad_zip": "OpenXML ZIP paketi geçersiz veya bozuk.",
        "encrypted_or_legacy": "OLE kapsayıcı algılandı. Şifreli veya eski Excel biçimi desteklenmiyor.",
        "unsupported_workbook": "Desteklenen XLSX/XLSM çalışma kitabı ilişkisi bulunamadı.",
        "xml_dependency": "defusedxml bulunamadı. Güvenli XML taraması kullanılamıyor.",
        "xlsx_dependency": "openpyxl bulunamadı. XLSX raporu oluşturulamadı.",
        "local_required": "Kaynak ve çıktı doğrudan yerel yol olmalı.",
        "temp_storage": "Onaylı geçici veri dizininde SQLite alanı veya yazma erişimi yetersiz.",
        "output_collision": "Rapor dizini zaten var veya yayın adı geçersiz.",
        "io": "Dosya okuma veya çıktı yazma işlemi başarısız. Erişim izinlerini ve boş alanı kontrol edin.",
        "unexpected": "Beklenmeyen çalışma hatası. Ayrıntılar kaynak gizliliği için ekrana yazılmadı.",
        "archive_limit": "Sıkıştırılmış paket boyutu sınırı aşıldı.",
        "directory_limit": "ZIP dizin boyutu veya giriş sayısı sınırı aşıldı.",
        "expansion_limit": "ZIP girişinin veya açılmış paketin boyut sınırı aşıldı.",
        "ratio_limit": "ZIP girişinin sıkıştırma oranı sınırı aşıldı.",
        "read_limit": "Toplam ZIP okuma bütçesi aşıldı.",
        "xml_limit": "XML derinliği veya toplam öğe bütçesi aşıldı.",
        "xml_record_limit": "Tek bir XML kaydının içeriği veya öğe bütçesi aşıldı.",
        "xml_forbidden": "XML paketinde DTD, entity veya dış referans bildirimi engellendi.",
        "xml_invalid": "OpenXML parçası geçerli XML içermiyor.",
        "zip_path": "ZIP girişinde geçersiz yol algılandı.",
        "zip_duplicate": "Yinelenen veya çakışan ZIP girişi algılandı.",
        "zip_entry": "Şifreli veya desteklenmeyen ZIP girişi algılandı.",
        "relationship_path": "Paket ilişkisinin hedef yolu geçersiz.",
    },
    "en": {
        "description": "ExcelLens offline workbook audit", "input": "Local .xlsx or .xlsm file",
        "mode": "Authorized analysis scope", "format": "Report format", "output": "Existing approved local output folder",
        "lang": "Console and report language", "check": "Offline environment check",
        "temp": "Permit a bounded temporary shared-string index under the profile output directory",
        "cells": "Maximum scanned cells (1–20,000,000)", "expanded": "Declared expanded ZIP limit in MiB (1–4096)",
        "ratio": "ZIP per-member compression ratio limit (1–1000)",
        "arguments": "Invalid option. See --help for supported arguments.",
        "prompt_input": "Source .xlsx/.xlsm path", "prompt_mode": "Authorized scope (metadata/structure/profile)",
        "prompt_format": "Report format (html/xlsx/both)", "prompt_output": "Existing approved local output directory",
        "prompt_check": "Enter 2 for environment check or press Enter for workbook audit",
        "start": "Opened source read-only. Pre-analysis integrity check and audit started.",
        "stage": "Analysis finished. Report preparation and final source verification are in progress.",
        "done": "Published report directory", "partial_result": "Partial result. See Audit Limits in the report.",
        "source_suffix": "Unsupported source format. Select .xlsx or .xlsm.",
        "source_unavailable": "Could not open the source as a regular file.",
        "output_required": "Specify an existing approved local directory with --output.",
        "temp_policy": "Temporary data permission is available in profile mode only.",
        "integrity": "The source changed or could not be reread. Publication was aborted.",
        "interrupted": "The user interrupted the audit.", "bad_zip": "Invalid or corrupt OpenXML ZIP package.",
        "encrypted_or_legacy": "OLE container detected. Encrypted or legacy Excel format is unsupported.",
        "unsupported_workbook": "No supported XLSX or XLSM workbook relationship was found.",
        "xml_dependency": "defusedxml is unavailable. Secure XML analysis is disabled.",
        "xlsx_dependency": "openpyxl is unavailable. Excel report generation is unavailable.",
        "local_required": "Source and output must use direct local paths.",
        "temp_storage": "The approved location has insufficient space or permissions for the SQLite index.",
        "output_collision": "The report directory already exists or the publication name is invalid.",
        "io": "Read or write failed. Check file permissions and disk space.",
        "unexpected": "Unexpected audit error. Details were withheld for source privacy.",
        "archive_limit": "The compressed package size limit was exceeded.",
        "directory_limit": "The ZIP directory size or entry count limit was exceeded.",
        "expansion_limit": "The ZIP member or expanded archive size limit was exceeded.",
        "ratio_limit": "A ZIP member exceeded the compression ratio limit.",
        "read_limit": "The ZIP read budget was exceeded.",
        "xml_limit": "The XML nesting depth or cumulative element budget was exceeded.",
        "xml_record_limit": "An XML record exceeded its content or element budget.",
        "xml_forbidden": "XML DTD, entity or external declarations were blocked.",
        "xml_invalid": "An OpenXML part contained invalid XML.",
        "zip_path": "Invalid ZIP member path.",
        "zip_duplicate": "Duplicate or conflicting ZIP entries.",
        "zip_entry": "Encrypted or unsupported ZIP entry.",
        "relationship_path": "Invalid package relationship target.",
    },
}
for language, translations in V2_TEXT.items():
    TEXT[language].update(translations)
TEXT["tr"].update({"cells":"En fazla taranacak hücre sayısı (seçili kaynak profiline kadar)",
                   "expanded":"Beyan edilen açılmış ZIP toplamı için MiB sınırı",
                   "temp_policy":"Geçici veri izni profile, architecture veya export modunda kullanılabilir."})
TEXT["en"].update({"cells":"Maximum scanned cells within the selected resource profile",
                   "expanded":"Declared expanded ZIP limit in MiB",
                   "temp_policy":"Temporary data permission requires profile, architecture or export mode."})


class PrivateParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(2, self.messages["arguments"] + "\n")


def clean_interactive_path(raw):
    """Strip PowerShell drag-and-drop '&' prefix and surrounding quotes safely."""
    text = raw.strip()
    if text.startswith("&") and len(text) > 1 and text[1].isspace():
        text = text[1:].strip()
    if len(text) >= 2 and text[0] == "'" and text[-1] == "'":
        text = text[1:-1].replace("''", "'")
    elif len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        text = text[1:-1]
    return text.strip()


def parser_for(lang):
    msg = TEXT[lang]
    parser = PrivateParser(prog="ExcelLens", description=msg["description"])
    parser.messages = msg
    parser.add_argument("source", nargs="?", type=Path, help=msg["input"])
    parser.add_argument("--mode", choices=MODES, default="metadata", help=msg["mode"])
    parser.add_argument("--format", choices=("html", "xlsx", "both"), default="html", help=msg["format"])
    parser.add_argument("--output", type=Path, help=msg["output"])
    parser.add_argument("--lang", choices=("tr", "en"), default=lang, help=msg["lang"])
    parser.add_argument("--check", action="store_true", help=msg["check"])
    parser.add_argument("--allow-temp-data", action="store_true", help=msg["temp"])
    parser.add_argument("--max-cells", type=int, help=msg["cells"])
    parser.add_argument("--max-expanded-mib", type=int, help=msg["expanded"])
    parser.add_argument("--max-ratio", type=int, help=msg["ratio"])
    parser.add_argument("--resource-profile", choices=("standard", "large"), default="standard",
                        help=msg["resource_profile"])
    parser.add_argument("--report-policy", choices=("redacted", "internal"), default="redacted",
                        help=msg["report_policy"])
    parser.add_argument("--allow-internal-names", action="store_true", help=msg["allow_internal"])
    parser.add_argument("--allow-data-export", action="store_true", help=msg["allow_export"])
    parser.add_argument("--allow-formula-data", action="store_true", help=msg["allow_formulas"])
    parser.add_argument("--analytical-sql", action="store_true", help=msg["analytical_sql"])
    parser.add_argument("--emit-plan", action="store_true", help=msg["emit_plan"])
    parser.add_argument("--plan", type=Path, help=msg["plan"])
    parser.add_argument("--region", action="append", default=[], help=msg["region"])
    parser.add_argument("--terminology", type=Path, help=msg["terminology"])
    parser.add_argument("--allow-visible-shared-strings", action="store_true",
                        help=msg["allow_visible_shared_strings"])
    parser.add_argument("--gui", action="store_true", help=msg["gui"])
    parser.add_argument("--cli", action="store_true", help=msg["cli"])
    return parser


def analyze_path(source, output, mode, requested, lang, limits, allow_temp=False, settings=None,
                 result_hook=None, progress_hook=None):
    msg = TEXT[lang]
    if source.suffix.lower() not in (".xlsx", ".xlsm"):
        raise AuditError("source_suffix", 2)
    if allow_temp and mode not in ("profile", "architecture", "export"):
        raise AuditError("temp_policy", 2)
    local_path(source)
    local_path(output)
    if not output.is_dir():
        raise AuditError("output_required", 2)
    resource_name = settings.resource_profile if settings else "standard"
    resource_headroom(output, resource_name)
    lexicon = read_lexicon(settings.terminology) if settings and settings.terminology else None
    def progress(cells):
        label = "Fiziksel hücre konumu" if lang == "tr" else "Physical cell positions"
        print(f"{label} {cells:,}", file=sys.stderr, flush=True)
        if progress_hook is not None:
            progress_hook(cells)
    policy = Policy(mode, output if allow_temp else None, settings.report_policy if settings else "redacted",
                    lexicon, resource_name, progress,
                    bool(settings and settings.allow_visible_shared_strings))
    try:
        if not stat.S_ISREG(source.stat().st_mode):
            raise AuditError("source_unavailable", 2)
        stream = source.open("rb")
    except OSError:
        raise AuditError("source_unavailable", 2) from None
    with stream:
        print(msg["start"], file=sys.stderr, flush=True)
        before = digest(stream, limits.archive_bytes)
        checked = False

        def verify():
            nonlocal checked
            checked = True
            try:
                local_path(source)
                with source.open("rb") as current:
                    current_digest = digest(current, limits.archive_bytes)
                if before != current_digest:
                    raise AuditError("integrity")
            except (OSError, AuditError):
                raise AuditError("integrity") from None

        try:
            result = analyze(stream, policy, limits)
        except Exception:
            verify()
            raise
        formats = ("html", "xlsx") if requested == "both" else (requested,)
        if "xlsx" in formats and not xlsx_available():
            result.partial.add("xlsx_dependency")
            formats = tuple(kind for kind in formats if kind != "xlsx")
        if not formats:
            verify()
            raise AuditError("xlsx_dependency", 3)
        print(msg["stage"], file=sys.stderr, flush=True)
        try:
            if settings and (settings.emit_plan or mode == "export"):
                def prepare(stage):
                    if mode == "export":
                        print(msg["export_stage"], file=sys.stderr, flush=True)
                        if settings.analytical_sql:
                            extract(stage, stream, policy, limits, result, before.hex(), settings.region,
                                    settings.plan, settings.allow_formula_data, analytical_sql=True)
                        else:
                            extract(stage, stream, policy, limits, result, before.hex(), settings.region,
                                    settings.plan, settings.allow_formula_data)
                    else:
                        json_file(stage / "model_plan.json", plan_document(result, before.hex()))

                target = publish(output, result, formats, lang, verify, prepare=prepare,
                                 seal=lambda stage: seal(stage, before.hex(), limits.export_bytes))
            else:
                target = publish(output, result, formats, lang, verify)
        except Exception:
            if not checked:
                verify()
            raise
    print(f'{msg["done"]} {target.name}')
    if result_hook is not None:
        result_hook(result, target)
    if result.partial:
        print(f'{msg["partial_result"]} [{", ".join(sorted(result.partial))}]', file=sys.stderr)
        return 3
    return 0


def _validated_run_params(args):
    if args.source is None:
        raise AuditError("arguments", 2)
    if args.output is None:
        raise AuditError("output_required", 2)
    if args.report_policy == "internal" and not args.allow_internal_names:
        raise AuditError("internal_permission", 2)
    if args.mode == "export" and not args.allow_data_export:
        raise AuditError("export_permission", 2)
    if (args.mode != "export" and (args.allow_data_export or args.allow_formula_data
                                    or args.plan or args.region or args.analytical_sql)
            or args.emit_plan and args.mode != "architecture"
            or args.allow_visible_shared_strings and args.mode not in ("profile", "architecture", "export")):
        raise AuditError("arguments", 2)
    if len(set(args.region)) != len(args.region) or any(not REGION_ID.fullmatch(key) for key in args.region):
        raise AuditError("invalid_plan_mapping", 2)
    base = Limits.for_profile(args.resource_profile)
    max_cells = base.cells if args.max_cells is None else args.max_cells
    max_expanded = base.expanded_bytes // 1024**2 if args.max_expanded_mib is None else args.max_expanded_mib
    max_ratio = base.ratio if args.max_ratio is None else args.max_ratio
    max_ceiling = 4096 if args.resource_profile == "standard" else 12288
    if not (1 <= max_cells <= base.cells and 1 <= max_expanded <= max_ceiling and 1 <= max_ratio <= 1000):
        raise AuditError("arguments", 2)
    return replace(base, cells=max_cells, expanded_bytes=max_expanded * 1024**2, ratio=max_ratio)


def run_audit_for_gui(argv, progress_hook=None):
    """Run the full CLI validation and audit pipeline in-process and return (status, result, target, error)."""
    lang = "en" if "--lang=en" in argv or any(a == "--lang" and b == "en" for a, b in zip(argv, argv[1:])) else "tr"
    captured = {}
    try:
        args = parser_for(lang).parse_args(list(argv))
        limits = _validated_run_params(args)
        status = analyze_path(
            args.source, args.output, args.mode, args.format, args.lang,
            limits, args.allow_temp_data, args,
            result_hook=lambda res, tgt: captured.update({"result": res, "target": tgt}),
            progress_hook=progress_hook,
        )
        return status, captured.get("result"), captured.get("target"), None
    except AuditError as exc:
        return exc.status, None, None, exc
    except (BadZipFile, CompressionError, struct.error):
        return 2, None, None, AuditError("bad_zip", 2)
    except OSError:
        return 5, None, None, AuditError("io", 5)
    except Exception:
        return 5, None, None, AuditError("unexpected", 5)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    lang = "en" if "--lang=en" in argv or any(a == "--lang" and b == "en" for a, b in zip(argv, argv[1:])) else "tr"
    messages = TEXT[lang]
    try:
        force_cli = argv == ["--cli"]
        if force_cli:
            argv = []
        if not argv:
            if not sys.stdin.isatty():
                raise AuditError("arguments", 2)
            print(messages["description"])
            if input(messages["prompt_check"] + " > ").strip() == "2":
                argv = ["--check"]
            else:
                source = clean_interactive_path(input(messages["prompt_input"] + " > "))
                mode = input("metadata/structure/profile/architecture/export [metadata] > ").strip() or "metadata"
                output = clean_interactive_path(input(messages["prompt_output"] + " > "))
                fmt = input(messages["prompt_format"] + " [html] > ").strip() or "html"
                if not source or not output:
                    raise AuditError("arguments", 2)
                argv = ["--mode", mode, "--output", output, "--format", fmt]
                if mode in ("architecture", "export"):
                    selection = input(messages["prompt_policy"] + " > ").strip() or "redacted"
                    argv.extend(["--report-policy", selection])
                    if selection == "internal" and input(messages["prompt_internal"] + " > ").strip() == "INTERNAL":
                        argv.append("--allow-internal-names")
                    if mode == "export" and input(messages["prompt_export"] + " > ").strip() == "EXPORT":
                        argv.append("--allow-data-export")
                argv.extend(["--", source])
        args = parser_for(lang).parse_args(argv)
        messages = TEXT[args.lang]
        if args.gui:
            if args.source is not None or args.check:
                raise AuditError("arguments", 2)
            from src.gui import launch
            return launch(lang=args.lang)
        if args.check:
            if args.source is not None:
                raise AuditError("arguments", 2)
            environment = check(args.output)
            print(json.dumps(environment, indent=2, ensure_ascii=False))
            if environment["output_write"] == "unavailable":
                return 5
            return 0 if environment["features"]["safe_xml"] else 3
        limits = _validated_run_params(args)
        return analyze_path(args.source, args.output, args.mode, args.format, args.lang,
                            limits, args.allow_temp_data, args)
    except (KeyboardInterrupt, EOFError):
        print(messages["interrupted"], file=sys.stderr)
        return 130
    except AuditError as exc:
        base_msg = messages.get(exc.code, messages["arguments"] + f" ({exc.code})")
        if exc.details:
            print(f"{base_msg} [{', '.join(exc.details)}]", file=sys.stderr)
        else:
            print(base_msg, file=sys.stderr)
        return exc.status
    except (BadZipFile, CompressionError, struct.error):
        print(messages["bad_zip"], file=sys.stderr)
        return 2
    except OSError:
        print(messages["io"], file=sys.stderr)
        return 5
    except Exception:
        print(messages["unexpected"], file=sys.stderr)
        return 5


if __name__ == "__main__":
    configure_stdio()
    raise SystemExit(main())
