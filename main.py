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
from src.storage import authorized_path, explain, io_code, is_disconnected, is_network, local_scratch, publish_tree
import src.exporter as _exporter_mod
from src.exporter import REGION_ID, extract, json_file, plan_document, read_lexicon, seal

_ORIG_MAIN_EXTRACT = extract
_ORIG_WRITE_EXTRACTED = _exporter_mod.write_extracted
_ORIG_DISK_USAGE = _exporter_mod.disk_usage
_ORIG_BUILD_ANALYTICAL = _exporter_mod.build_analytical_projection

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
        "engine": "Analiz ve veri motoru seçimi (auto, v2, legacy)",
        "export_duckdb": "Seçili canonical veriden hardened DuckDB (analytics/analytical.duckdb) üret",
        "export_parquet": "Seçili canonical veriden doğrulanmış Parquet dosyaları (analytics/*.parquet) üret",
        "memory_limit_mb": "V2 geçici bellek bütçesi (MiB)",
        "threads": "V2 analitik motor iş parçacığı sayısı",
        "cancelled": "İşlem kullanıcı tarafından iptal edildi.",
        "gui": "Modern masaüstü grafik arayüzünü başlat",
        "cli": "Etkileşimli terminal sihirbazını zorla",
        "region_overrides": "Manuel bölge sınırları JSON dosyası",
        "model_sqlite": "Onaylı model için ek SQLite kopyası (model/data_model.sqlite) üret",
        "invalid_override": "Manuel bölge tanım dosyası geçersiz veya kapsam dışı.",
        "restricted_override": "Manuel bölge tanımı gizli veya korumalı alana erişemez.",
        "invalid_contract": "İş ortağı şema kontratı JSON dosyası geçersiz.",
        "invalid_batch_manifest": "Toplu işlem bildirim dosyası geçersiz.",
        "incompatible_consolidation": "Uyumsuz para birimi, ölçek veya iş düzeyi birleştirilemez.",
        "batch_manifest": "Çoklu çalışma kitabı toplu iş bildirim JSON dosyası",
        "batch_folder": "Yerel .xlsx/.xlsm dosyaları içeren toplu iş klasörü",
        "batch_recursive": "Alt klasörleri özyinelemeli olarak tara",
        "partner": "Varsayılan iş ortağı kimliği",
        "period": "Varsayılan raporlama dönemi",
        "contract": "Varsayılan iş ortağı şema kontratı JSON dosyası",
        "approved_mappings": "Varsayılan onaylı sütun eşleştirme JSON dosyası",
        "batch_resume": "Yerel SQLite kontrol noktasından uyumlu işleri sürdür",
        "batch_retry_failed": "Başarısız/karantinadaki öğeleri yeniden dene",
        "batch_fail_fast": "İlk hata veya karantina sonucunda kuyruğu durdur",
        "allow_consolidation": "Onaylı Bronze/Silver/Gold birleştirilmiş DuckDB üret (--allow-data-export gerektirir)",
        "batch_max_workers": "Toplu iş eşzamanlı çalışan sayısı (varsayılan 1, maks 4)",
        "batch_job_id": "Toplu iş çalıştırma ve kontrol noktası kimliği",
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
        "engine": "Analysis and data engine selection (auto, v2, legacy)",
        "export_duckdb": "Emit hardened DuckDB database (analytics/analytical.duckdb) alongside canonical export",
        "export_parquet": "Emit verified Parquet files (analytics/*.parquet) alongside canonical export",
        "memory_limit_mb": "V2 bounded memory budget in MiB",
        "threads": "V2 analytical engine thread count",
        "cancelled": "Operation cancelled by user.",
        "gui": "Launch the offline desktop GUI",
        "cli": "Force the interactive terminal prompt",
        "region_overrides": "Manual region boundary override JSON file",
        "model_sqlite": "Also emit SQLite mirror (model/data_model.sqlite) alongside DuckDB model",
        "invalid_override": "Manual region override file is invalid or out of bounds.",
        "restricted_override": "Manual region override cannot expose hidden or protected scope.",
        "invalid_contract": "Partner schema contract JSON file is invalid.",
        "invalid_batch_manifest": "Batch manifest JSON file is invalid.",
        "incompatible_consolidation": "Incompatible currency, unit scale, or business grain cannot be consolidated.",
        "batch_manifest": "Multi-workbook batch job manifest JSON file",
        "batch_folder": "Local folder containing .xlsx/.xlsm workbooks for batch execution",
        "batch_recursive": "Recursively scan subfolders inside --batch-folder",
        "partner": "Default partner identifier for folder/file batch items",
        "period": "Default reporting period for folder/file batch items",
        "contract": "Default versioned PartnerContract JSON file",
        "approved_mappings": "Default approved column mapping JSON file",
        "batch_resume": "Resume verified work from local SQLite checkpoint database",
        "batch_retry_failed": "Retry only failed/quarantined batch items from checkpoint",
        "batch_fail_fast": "Stop remaining queue on first failed/quarantined workbook",
        "allow_consolidation": "Build consolidated Bronze/Silver/Gold DuckDB (requires --allow-data-export)",
        "batch_max_workers": "Bounded batch worker count (default 1, max 4)",
        "batch_job_id": "Batch job and checkpoint identifier",
    },
}

TEXT = {
    "tr": {
        "description": "ExcelLens çevrimdışı çalışma kitabı denetimi",
        "input": "Yerel veya yetkili Windows paylaşımındaki .xlsx ya da .xlsm dosyası", "mode": "Kurum izniniz kapsamındaki analiz seviyesi",
        "format": "Rapor biçimi", "output": "Onaylı mevcut çıktı dizini (yerel veya Windows paylaşımı; toplu işlemde yalnızca yerel)",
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
        "output_required": "--output için mevcut ve onaylı bir dizin gerekli.",
        "temp_policy": "Geçici veri izni yalnızca profile modunda kullanılabilir.",
        "integrity": "Kaynak analiz sırasında değişti veya yeniden okunamadı. Rapor yayımlanmadı.",
        "interrupted": "İşlem kullanıcı tarafından kesildi.",
        "bad_zip": "OpenXML ZIP paketi geçersiz veya bozuk.",
        "encrypted_or_legacy": "OLE kapsayıcı algılandı. Şifreli veya eski Excel biçimi desteklenmiyor.",
        "unsupported_workbook": "Desteklenen XLSX/XLSM çalışma kitabı ilişkisi bulunamadı.",
        "xml_dependency": "defusedxml bulunamadı. Güvenli XML taraması kullanılamıyor.",
        "xlsx_dependency": "openpyxl bulunamadı. XLSX raporu oluşturulamadı.",
        "local_required": "Bu konum desteklenmiyor. Bağlantı veya bulut eşitlemeli olmayan bir klasör kullanın. Toplu işlemler yalnızca yerel yolları destekler.",
        "unsupported_storage": "Desteklenmeyen ağ konumu. Yalnızca Windows dosya paylaşımları (SMB) kullanılabilir.",
        "restricted_storage_reparse": "Paylaşım yolu bir bağlantı veya bulut yer tutucusu içeriyor.",
        "network_unavailable": "Paylaşılan klasöre ulaşılamıyor. Ağ bağlantısını kontrol edip yeniden deneyin.",
        "access_denied": "Windows bu dosyaya veya klasöre erişimi reddetti.",
        "sharing_violation": "Dosya başka bir uygulama tarafından kilitli.",
        "network_output_exists": "Çıktı paylaşılan klasörde zaten var. Hiçbir dosya değiştirilmedi.",
        "output_uncertain": "Paylaşılan klasördeki çıktı doğrulanamadı ve eksik olabilir. Kullanmadan önce hedefi kontrol edin.",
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
        "description": "ExcelLens offline workbook audit", "input": "Local .xlsx or .xlsm file, or one on an authorized Windows share",
        "mode": "Authorized analysis scope", "format": "Report format", "output": "Existing approved output folder (local or Windows share; batch jobs are local only)",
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
        "output_required": "Specify an existing approved directory with --output.",
        "temp_policy": "Temporary data permission is available in profile mode only.",
        "integrity": "The source changed or could not be reread. Publication was aborted.",
        "interrupted": "The user interrupted the audit.", "bad_zip": "Invalid or corrupt OpenXML ZIP package.",
        "encrypted_or_legacy": "OLE container detected. Encrypted or legacy Excel format is unsupported.",
        "unsupported_workbook": "No supported XLSX or XLSM workbook relationship was found.",
        "xml_dependency": "defusedxml is unavailable. Secure XML analysis is disabled.",
        "xlsx_dependency": "openpyxl is unavailable. Excel report generation is unavailable.",
        "local_required": "This location is unsupported. Use a folder that is not a link or cloud-synced. Batch jobs support local paths only.",
        "unsupported_storage": "Unsupported network location. Only Windows file shares (SMB) can be used.",
        "restricted_storage_reparse": "The shared path contains a link or a cloud placeholder.",
        "network_unavailable": "The shared folder is unavailable. Check the network connection and try again.",
        "access_denied": "Windows denied access to this file or folder.",
        "sharing_violation": "Another application has locked the file.",
        "network_output_exists": "The output already exists on the shared folder. No file was replaced.",
        "output_uncertain": "The output on the shared folder could not be confirmed and may be incomplete. Check it before use.",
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
    parser.add_argument("--engine", choices=("auto", "v2", "legacy"), default="auto", help=msg["engine"])
    parser.add_argument("--export-duckdb", action="store_true", help=msg["export_duckdb"])
    parser.add_argument("--export-parquet", action="store_true", help=msg["export_parquet"])
    parser.add_argument("--memory-limit-mb", type=int, help=msg["memory_limit_mb"])
    parser.add_argument("--threads", type=int, help=msg["threads"])
    parser.add_argument("--region-overrides", type=Path, help=msg["region_overrides"])
    parser.add_argument("--model-sqlite", action="store_true", help=msg["model_sqlite"])
    parser.add_argument("--batch-manifest", type=Path, help=msg["batch_manifest"])
    parser.add_argument("--batch-folder", type=Path, help=msg["batch_folder"])
    parser.add_argument("--batch-recursive", action="store_true", help=msg["batch_recursive"])
    parser.add_argument("--partner", default="default_partner", help=msg["partner"])
    parser.add_argument("--period", default="unspecified", help=msg["period"])
    parser.add_argument("--contract", type=Path, help=msg["contract"])
    parser.add_argument("--approved-mappings", type=Path, help=msg["approved_mappings"])
    parser.add_argument("--batch-resume", action="store_true", help=msg["batch_resume"])
    parser.add_argument("--batch-retry-failed", action="store_true", help=msg["batch_retry_failed"])
    parser.add_argument("--batch-fail-fast", action="store_true", help=msg["batch_fail_fast"])
    parser.add_argument("--allow-consolidation", action="store_true", help=msg["allow_consolidation"])
    parser.add_argument("--batch-max-workers", type=int, default=1, help=msg["batch_max_workers"])
    parser.add_argument("--batch-job-id", default="batch_default", help=msg["batch_job_id"])
    parser.add_argument("--version", action="store_true", help="Show product, engine, and build version information")
    parser.add_argument("--gui", action="store_true", help=msg["gui"])
    parser.add_argument("--legacy-gui", action="store_true", help="Launch legacy V2 Tkinter GUI")
    parser.add_argument("--cli", action="store_true", help=msg["cli"])
    return parser


def _source_error(exc, source, default):
    """Keep local codes unchanged and separate network causes where Windows reports them."""
    return AuditError(io_code(explain(exc, source), default) if is_network(source) else default, 2)


def analyze_path(source, output, mode, requested, lang, limits, allow_temp=False, settings=None,
                 result_hook=None, progress_hook=None, cancel_token=None, stage_hook=None):
    options = (mode, requested, lang, limits, allow_temp, settings,
               result_hook, progress_hook, cancel_token, stage_hook)
    if source.suffix.lower() not in (".xlsx", ".xlsm") or not is_network(output):
        return _analyze_path(source, output, None, *options)
    # Databases, indexes and staging stay in local scratch. Only the finished folder reaches the share.
    authorized_path(output)
    if not output.is_dir():
        raise AuditError("output_required", 2)
    with local_scratch() as scratch:
        return _analyze_path(source, scratch, output, *options)


def _analyze_path(source, output, share, mode, requested, lang, limits, allow_temp, settings,
                  result_hook, progress_hook, cancel_token, stage_hook):
    msg = TEXT[lang]
    if source.suffix.lower() not in (".xlsx", ".xlsm"):
        raise AuditError("source_suffix", 2)
    if allow_temp and mode not in ("profile", "architecture", "export"):
        raise AuditError("temp_policy", 2)
    try:
        authorized_path(source)
    except OSError as exc:
        raise _source_error(exc, source, "source_unavailable") from None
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
    engine_name = getattr(settings, "engine", "auto") if settings else "auto"
    mem_mb = getattr(settings, "memory_limit_mb", None) if settings else None
    thread_cnt = getattr(settings, "threads", None) if settings else None
    raw_overrides = None
    ov_path = getattr(settings, "region_overrides", None) if settings else None
    if ov_path is not None:
        from src.v2.regions import read_region_overrides
        raw_overrides = read_region_overrides(ov_path)
    try:
        if not stat.S_ISREG(source.stat().st_mode):
            raise AuditError("source_unavailable", 2)
        stream = source.open("rb")
    except OSError as exc:
        raise _source_error(exc, source, "source_unavailable") from None
    with stream:
        from contextlib import ExitStack
        print(msg["start"], file=sys.stderr, flush=True)
        before = digest(stream, limits.archive_bytes)
        checked = False

        def verify():
            nonlocal checked
            checked = True
            try:
                authorized_path(source)
                with source.open("rb") as current:
                    current_digest = digest(current, limits.archive_bytes)
                if before != current_digest:
                    raise AuditError("integrity")
            except (OSError, AuditError) as exc:
                if isinstance(exc, OSError) and is_disconnected(explain(exc, source)):
                    raise AuditError("network_unavailable", 5) from None
                raise AuditError("integrity") from None

        with ExitStack() as session_stack:
            staging_session = None
            if engine_name in ("auto", "v2") and mode in ("architecture", "export"):
                from src.v2.staging import AuthorizedStagingSession, StagingConfig

                allow_sess_temp = bool(allow_temp or mode == "export")
                st_cfg = StagingConfig(
                    memory_budget_bytes=(mem_mb or 512) * 1024 * 1024,
                    disk_budget_bytes=limits.export_bytes if mode == "export" else limits.disk_bytes,
                    threads=thread_cnt or 4,
                    allow_temp_storage=allow_sess_temp,
                    temp_root=output if allow_sess_temp else None,
                    allow_persistent_export=(mode == "export"),
                )
                staging_session = session_stack.enter_context(
                    AuthorizedStagingSession(
                        st_cfg,
                        source_sha256=before.hex(),
                        allow_canonical_cache=(mode == "export"),
                        limits=limits,
                    )
                )

            policy = Policy(
                mode, output if allow_temp else None, settings.report_policy if settings else "redacted",
                lexicon, resource_name, progress,
                bool(settings and settings.allow_visible_shared_strings),
                engine=engine_name,
                cancellation=cancel_token,
                memory_limit_mb=mem_mb,
                threads=thread_cnt,
                stage_hook=stage_hook,
                region_overrides=raw_overrides,
                staging_session=staging_session,
            )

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
                            want_duckdb = bool(getattr(settings, "export_duckdb", False))
                            want_parquet = bool(getattr(settings, "export_parquet", False))
                            legacy_patched = (
                                extract is not _ORIG_MAIN_EXTRACT
                                or _exporter_mod.write_extracted is not _ORIG_WRITE_EXTRACTED
                                or _exporter_mod.disk_usage is not _ORIG_DISK_USAGE
                                or _exporter_mod.build_analytical_projection is not _ORIG_BUILD_ANALYTICAL
                            )
                            if (engine_name == "legacy" or legacy_patched) and not (want_duckdb or want_parquet):
                                if settings.analytical_sql:
                                    extract(stage, stream, policy, limits, result, before.hex(), settings.region,
                                            settings.plan, settings.allow_formula_data, analytical_sql=True)
                                else:
                                    extract(stage, stream, policy, limits, result, before.hex(), settings.region,
                                            settings.plan, settings.allow_formula_data)
                            else:
                                from src.v2.exporter import extract_v2
                                extract_v2(
                                    stage, stream, policy, limits, result, before.hex(), settings.region,
                                    settings.plan, settings.allow_formula_data,
                                    analytical_sql=bool(settings.analytical_sql),
                                    export_duckdb=want_duckdb,
                                    export_parquet=want_parquet,
                                    threads=thread_cnt or 4,
                                    memory_limit_mb=mem_mb or 512,
                                    cancellation=cancel_token,
                                    staging_session=staging_session,
                                    model_sqlite=bool(getattr(settings, "model_sqlite", False)),
                                )
                        else:
                            json_file(stage / "model_plan.json", plan_document(result, before.hex()))
                            advice = getattr(result, "schema_advice", None)
                            if advice is not None:
                                json_file(stage / "transformation_plan_v2.json", advice.plan_v2_draft)
                                json_file(stage / "schema_advisor.json", advice.to_dict())
                                docs_dir = stage / "documentation"
                                docs_dir.mkdir(exist_ok=True)
                                from src.v2.schema_advisor import (
                                    render_as_is_mermaid,
                                    render_as_is_svg,
                                    render_mermaid_erd,
                                    render_to_be_mermaid,
                                    render_to_be_svg,
                                )
                                (docs_dir / "as_is_erd.svg").write_text(render_as_is_svg(result, advice, lang), encoding="utf-8")
                                (docs_dir / "to_be_erd.svg").write_text(render_to_be_svg(result, advice, lang), encoding="utf-8")
                                (docs_dir / "as_is.mmd").write_text(render_as_is_mermaid(result, advice), encoding="utf-8")
                                (docs_dir / "to_be_erd.mmd").write_text(render_to_be_mermaid(result, advice), encoding="utf-8")
                                (docs_dir / "erd.mmd").write_text(render_mermaid_erd(result, advice), encoding="utf-8")

                    target = publish(output, result, formats, lang, verify, prepare=prepare,
                                     seal=lambda stage: seal(stage, before.hex(), limits.export_bytes))
                else:
                    target = publish(output, result, formats, lang, verify)
                if share is not None:
                    target = publish_tree(target, share / target.name, cancel_token.check if cancel_token else None)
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


def _is_batch_args(args) -> bool:
    return bool(getattr(args, "batch_manifest", None) or getattr(args, "batch_folder", None))


def _validated_run_params(args):
    is_batch = _is_batch_args(args)
    if args.source is None and not is_batch:
        raise AuditError("arguments", 2)
    if args.source is not None and is_batch:
        raise AuditError("arguments", 2)
    if args.output is None:
        raise AuditError("output_required", 2)
    if args.report_policy == "internal" and not args.allow_internal_names:
        raise AuditError("internal_permission", 2)
    if getattr(args, "allow_consolidation", False) and (not args.allow_data_export or args.mode != "export"):
        raise AuditError("export_permission", 2)
    if not (1 <= getattr(args, "batch_max_workers", 1) <= 4):
        raise AuditError("arguments", 2)
    if args.mode == "export" and not args.allow_data_export and not is_batch:
        raise AuditError("export_permission", 2)
    if (args.mode != "export" and (args.allow_data_export or args.allow_formula_data
                                    or args.analytical_sql or getattr(args, "export_duckdb", False)
                                    or getattr(args, "export_parquet", False) or getattr(args, "model_sqlite", False)
                                    or args.plan or args.region or getattr(args, "allow_consolidation", False))
            or (getattr(args, "model_sqlite", False) and not args.plan and not getattr(args, "allow_consolidation", False))
            or (getattr(args, "region_overrides", None) is not None and args.mode not in ("architecture", "export"))
            or args.allow_internal_names and args.report_policy != "internal"
            or args.emit_plan and args.mode != "architecture"
            or args.allow_visible_shared_strings and args.mode not in ("profile", "architecture", "export")):
        raise AuditError("arguments", 2)
    mem_mb = getattr(args, "memory_limit_mb", None)
    threads = getattr(args, "threads", None)
    if mem_mb is not None and not (16 <= mem_mb <= 65536):
        raise AuditError("arguments", 2)
    if threads is not None and not (1 <= threads <= 64):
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


def _run_batch_cli(args, limits):
    """Execute offline batch manifest/folder workflow via LocalBatchOrchestrator."""
    from src.contracts import AuthorizationScope
    from src.v2.batch import LocalBatchOrchestrator, PartnerBatchItemSpec, PartnerBatchJobConfig, discover_batch_inputs
    from src.v2.batch_reporter import write_batch_reports

    local_path(args.output)
    if not args.output.is_dir():
        raise AuditError("output_required", 2)
    items, _ = discover_batch_inputs(
        folder=args.batch_folder,
        recursive=bool(args.batch_recursive),
        manifest_path=args.batch_manifest,
    )
    # Apply CLI folder defaults only when manifest did not set item-level values
    default_auth = AuthorizationScope(
        allow_visible_shared_strings=bool(args.allow_visible_shared_strings),
        allow_internal_names=bool(args.allow_internal_names),
        allow_data_export=bool(args.allow_data_export),
        allow_formula_data=bool(args.allow_formula_data),
        allow_temp_data=bool(args.allow_temp_data),
    )
    final_items = []
    for it in items:
        if args.batch_folder is not None and args.batch_manifest is None:
            final_items.append(PartnerBatchItemSpec(
                item_id=it.item_id,
                source_path=it.source_path,
                partner_id=args.partner,
                reporting_period=args.period,
                expected_sha256=it.expected_sha256,
                contract_path=args.contract or it.contract_path,
                approved_mapping_path=args.approved_mappings or it.approved_mapping_path,
                authorization=default_auth,
                limits=limits,
            ))
        else:
            final_items.append(it)

    cfg = PartnerBatchJobConfig(
        job_id=args.batch_job_id,
        output_root=args.output,
        items=tuple(final_items),
        limits=limits,
        mode=args.mode,
        report_policy=args.report_policy,
        engine="v2",
        max_workers=int(args.batch_max_workers),
        fail_fast=bool(args.batch_fail_fast),
        resume=bool(args.batch_resume),
        retry_failed=bool(args.batch_retry_failed),
        allow_consolidation=bool(args.allow_consolidation),
        allow_data_export=bool(args.allow_data_export),
        export_duckdb=bool(args.export_duckdb or args.allow_consolidation),
        export_parquet=bool(args.export_parquet),
        model_sqlite=bool(args.model_sqlite),
        default_contract_path=args.contract,
    )
    orch = LocalBatchOrchestrator()
    summary = orch.run_partner_batch(cfg)
    reports = write_batch_reports(args.output, summary, write_xlsx=(args.format in ("xlsx", "both")))
    print(json.dumps({"job_id": summary["job_id"], "status": summary["status"], "counts": summary["counts"], "reports": reports}, ensure_ascii=False))
    st = summary["status"]
    if st == "cancelled":
        return 130
    if st == "failed":
        return 4
    if st == "partial":
        return 3
    return 0


def run_audit_for_gui(argv, progress_hook=None, cancel_token=None, stage_hook=None):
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
            cancel_token=cancel_token,
            stage_hook=stage_hook,
        )
        return status, captured.get("result"), captured.get("target"), None
    except KeyboardInterrupt:
        return 130, None, None, AuditError("interrupted", 130)
    except AuditError as exc:
        return exc.status, None, None, exc
    except Exception as exc:
        if getattr(exc, "code", None) == "cancelled" or exc.__class__.__name__ == "CancelledError":
            return 130, None, None, AuditError("cancelled", 130)
        if isinstance(exc, (BadZipFile, CompressionError, struct.error)):
            return 2, None, None, AuditError("bad_zip", 2)
        if isinstance(exc, OSError):
            return 5, None, None, AuditError("io", 5)
        return 5, None, None, AuditError("unexpected", 5)


def main(argv=None):
    configure_stdio()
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
        if getattr(args, "version", False):
            from src.version import version_info
            print(json.dumps(version_info(), indent=2, ensure_ascii=False))
            return 0
        if getattr(args, "legacy_gui", False):
            if args.source is not None or args.check:
                raise AuditError("arguments", 2)
            from src.gui import launch
            return launch(lang=args.lang)
        if args.gui:
            if args.check:
                raise AuditError("arguments", 2)
            from src.explorer.app import launch as launch_explorer
            if not any(a == "--lang" or a.startswith("--lang=") for a in argv):
                from PySide6.QtCore import QLocale
                args.lang = "tr" if QLocale.system().language() == QLocale.Language.Turkish else "en"
            return launch_explorer(initial_path=args.source, lang=args.lang)
        if args.check:
            if args.source is not None:
                raise AuditError("arguments", 2)
            environment = check(args.output)
            print(json.dumps(environment, indent=2, ensure_ascii=False))
            if environment["output_write"] == "unavailable":
                return 5
            return 0 if environment["features"]["safe_xml"] else 3
        limits = _validated_run_params(args)
        if _is_batch_args(args):
            return _run_batch_cli(args, limits)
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
    except OSError as exc:
        print(messages["network_unavailable" if is_disconnected(exc) else "io"], file=sys.stderr)
        return 5
    except Exception as exc:
        if exc.__class__.__name__ == "CancelledError":
            print(messages["cancelled"], file=sys.stderr)
            return 130
        print(messages["unexpected"], file=sys.stderr)
        return 5


if __name__ == "__main__":
    configure_stdio()
    raise SystemExit(main())
