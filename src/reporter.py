"""Render the same allowlisted metrics to static HTML and literal XLSX cells."""
from collections.abc import Callable
from dataclasses import fields
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import os
import re

from . import __version__
from .guidance import build_recommendations
from .models import AnalysisResult, Metric, SECTIONS, ARCH_SECTIONS
from .security import AuditError, local_path

SECTION_TR = (
    "Özet", "Yapı", "Veri Profili", "Formüller", "Bağımlılıklar", "Makrolar",
    "Bağlantılar", "KPI Adayları", "Bulgular", "Metodoloji", "Denetim Sınırları",
)
HEADERS = {
    "tr": ("Kapsam", "Ölçüm", "Değer", "Durum", "Gözlem", "Açıklama"),
    "en": ("Scope", "Metric", "Value", "Status", "Observations", "Notes"),
}
ARCH_TR = ("Bölgeler", "Semantik", "İlişkiler", "Mevcut Mimari", "Önerilen Mimari", "Doğrulama")
PROFILE_KEYS = ("missing_rate", "uniqueness", "mean", "sample_variance", "iqr", "mad")
V2_METHODS = {
    "tr": (
        ("Bölge keşfi", "Excel Table önceliklidir. Seyrek fiziksel satır geçişi yan yana ve alt alta "
         "başlık adaylarını izler. Boşluk, tekrar başlık ve toplam satırı aday gövdeyi sınırlar."),
        ("Semantik kanıt", "Jaccard |A∩B|/|A∪B|, boş birleşimde N/A. Başlık 0,35, tip 0,50 ve "
         "benzersizlik 0,15. Eksik kanıt paydadan çıkar. Eşik 0,58 ve aday farkı 0,12. "
         "Birim, dönem ve kavram çatışmaları eşleştirmeyi engeller."),
        ("İlişkiler", "Inclusion = |Vx∩Vy|/|Vx|. Satır kapsamı eşleşen boş olmayan kayıt / boş olmayan "
         "kayıt. Boş payda N/A. FD, aynı determinantın tüm uygun bağımlı değerlerini karşılaştırır. "
         "H(X) = −Σ p log₂ p. Ölçüler tam, örneklem veya kısmi olarak etiketlenir."),
        ("Öncelik", "0,40 kanıt + 0,20 karmaşıklık + 0,25 etki + 0,15 (1−risk). "
         "0–1 ölçekli kural tabanlı değerlendirme. İş tanımı ekipçe doğrulanır."),
        ("Canonical doğrulama", "Seçilen bölgelerde ikinci kaynak akışı ile SQLite satır kimliği, "
         "satır varlığı ve tüm typed hücreler birebir karşılaştırılır. Onaylı ayrıştırmada "
         "birleşim kaynak sırasını ve tekrarlarını korumalıdır. Formül önbelleği yeniden hesaplanmaz."),
    ),
    "en": (
        ("Region discovery", "Declared Excel Tables take priority. Sparse physical rows track "
         "adjacent and stacked candidate blocks. Separators, repeated headers and totals close inferred bodies."),
        ("Semantic evidence", "Jaccard = |A∩B|/|A∪B|, N/A for an empty union. "
         "Header 0.35, type 0.50 and uniqueness 0.15. Missing evidence leaves the denominator. "
         "Minimum 0.58, margin 0.12. Conflicting terms, periods or units block matching."),
        ("Relationships", "Inclusion = |Vx∩Vy|/|Vx|. Row coverage = matched nonblank rows / nonblank rows. "
         "Empty denominators give N/A. FD compares dependent values per determinant. "
         "Entropy H(X) = −Σ p log₂ p. Coverage states mark exact, sampled and partial work."),
        ("Priority", "0.40 evidence + 0.20 complexity + 0.25 impact + 0.15 (1−risk). "
         "Rule-based inputs on 0–1 scales require owner confirmation."),
        ("Canonical verification", "A second source scan compares row identity, physical presence, "
         "and typed cells with SQLite. Approved decomposition rejoins against source identity and multiplicity. "
         "Formula cache freshness remains unknown."),
    ),
}
TR = {
    "Workbook": "Çalışma kitabı", "archive_bytes": "Sıkıştırılmış boyut (bayt)",
    "expanded_bytes": "Beyan edilen açılmış boyut (bayt)", "entries": "Paket dosyaları",
    "worksheet_scan": "Çalışma sayfası taraması", "scanned_cells": "Taranan hücreler",
    "scanned_rows": "Taranan satırlar", "workbook_protection": "Kitap koruması",
    "worksheets": "Çalışma sayfası bileşenleri", "tables": "Tablo bileşenleri",
    "chartsheets": "Grafik sayfaları", "charts": "Grafikler", "styles": "Stil bileşenleri",
    "defined_names": "Tanımlı adlar", "pivot_caches": "Pivot önbellekleri",
    "pivot_records": "Pivot kayıt bileşenleri", "pivots": "Pivot tablolar",
    "external_workbooks": "Dış çalışma kitapları", "shared_strings": "Ortak metin bileşenleri",
    "connection_parts": "Bağlantı bileşenleri", "data_model": "Veri Modeli",
    "calculation_chain": "Hesaplama zinciri", "query_tables": "Sorgu tabloları",
    "pivot_cache_refs": "Pivot önbellek referansları", "external_refs": "Dış referans kayıtları",
    "observed_extent": "Gözlenen alan", "declared_extent": "Beyan edilen alan",
    "visibility": "Görünürlük", "visible": "Görünür", "hidden": "Gizli", "veryHidden": "Çok gizli",
    "region_rows": "Bölge satırları", "region_columns": "Bölge sütunları", "mean": "Ortalama",
    "sample_variance": "Örneklem varyansı", "missing_rate": "Eksik oranı",
    "uniqueness": "Benzersizlik", "duplicate_candidates": "Yinelenen kayıt adayları",
    "numeric_summary": "Sayısal özet", "type_distribution": "Tip dağılımı",
    "formulas": "Formüller", "cached_formulas": "Önbellek değeri olan formüller",
    "shared_formulas": "Paylaşılan formüller", "volatile_formulas": "Volatile formüller",
    "dynamic_formulas": "Dinamik formüller", "repeated_patterns": "Tekrarlanan örüntüler",
    "unresolved_formulas": "Çözümlenemeyen formüller", "max_depth": "En büyük işlev derinliği",
    "full_column": "Tam sütun referansları", "full_row": "Tam satır referansları",
    "sheet_graph": "Sayfa grafı", "cell_graph": "Hücre grafı", "edges": "Kenarlar",
    "vertices": "Düğümler", "in_degree": "Giriş derecesi", "out_degree": "Çıkış derecesi",
    "cycle_components": "Döngülü bileşenler", "cycle_members": "Döngü üyeleri",
    "longest_dag": "DAG en uzun zinciri", "source_to_dependent": "Kaynak → bağımlı",
    "connection_type": "Bağlantı türü", "stored_command": "Kayıtlı komut varlığı",
    "target_alias": "Hedef tablo takma adı", "sql_summary": "SQL özeti",
    "version": "Sürüm", "mode": "Analiz seviyesi", "integrity": "Kaynak bütünlüğü",
    "analysis_status": "Analiz durumu", "seconds": "Analiz süresi (saniye)",
    "complete": "Tamamlandı", "verified": "Analiz öncesi ve sonrası SHA-256 eşleşti",
    "metadata": "Envanter", "structure": "Yapı", "profile": "Profil",
    "partial": "Kısmi", "not_available": "Kullanılamıyor", "exact": "Tam gözlem",
    "sampled": "Örneklem", "declared": "Beyan edilen", "inferred": "Çıkarım",
    "candidate": "Aday", "unresolved": "Çözümlenmedi",
    "detected_not_parsed": "Saptandı, içerik ayrıştırılmadı",
    "privacy_suppressed": "Gizlilik eşiği", "privacy_or_unknown": "Gizlilik eşiği veya bilinmeyen değer",
    "homogeneous_numeric_required": "Tek tür ve yeterli sayıda sayısal gözlem gerekir",
    "density_candidate": "İlk yoğun başlıktan çıkarılan bölge",
    "excel_table": "Excel Table tanımı", "type7": "Tam gözlem, tip 7",
    "reservoir": "Sabit tohumlu rezervuar, tip 7", "restricted": "İzin kapsamı dışında",
    "absent": "Bileşen bulunamadı", "not_run": "Bu kapsamda sonuç üretilmedi",
    "review_recalculation": "Orta öncelik • Statik işlev listesi • Yeniden hesaplama davranışını Excel'de inceleyin.",
    "review_dependencies": "Orta öncelik • A1 kapsamı • Dinamik ve dış referansları yetkili ortamda inceleyin.",
    "review_full_columns": "Düşük öncelik • Statik referans • Referans kapsamını inceleyin.",
    "table_header": "Tablo başlığı • Terim eşleşmesi • İş tanımı ekip tarafından doğrulanmalı",
    "density_header": "Yoğun satır başlığı • Terim eşleşmesi • İş tanımı ekip tarafından doğrulanmalı",
    "defined_name": "Tanımlı ad • İzinli statik hedef • İş tanımı ekip tarafından doğrulanmalı",
    "formula_dependency": "Statik bağımlılık ve işlem • İş tanımı ekip tarafından doğrulanmalı",
    "xml_dependency": "defusedxml bulunamadı. Yalnızca ZIP envanteri üretildi.",
    "xlsx_dependency": "openpyxl bulunamadı. XLSX raporu oluşturulamadı.",
    "no_region": "Uygun tablo veya yoğun başlık bölgesi bulunamadı.",
}
TR.update({
    "architecture": "Mimari", "export": "Canonical veri ihracı", "report_policy": "Ad gösterme politikası",
    "resource_profile": "Kaynak profili", "internal": "Kurum içi", "redacted": "Takma adlı",
    "explicit": "Tanımlı Excel tablosu", "inferred": "Çıkarım", "Regions": "Bölgeler",
    "observation_coverage": "Gözlem kapsamı", "column_role": "Sütun rolü", "table_role": "Tablo rolü",
    "entropy_bits": "Entropi (bit)", "row_coverage": "Satır kapsamı", "inclusion": "İçerilme",
    "single_key": "Tekil anahtar adayı", "composite_key": "Bileşik anahtar adayı",
    "possible_fk": "Dış anahtar adayı", "canonical_roundtrip": "Canonical satır karşılaştırması",
    "model_reconciliation": "Model mutabakatı", "resolved_named": "Çözülen tanımlı adlar",
    "resolved_structured": "Çözülen tablo referansları", "identifier": "Tanımlayıcı",
    "temporal": "Zaman", "dimension": "Boyut", "numeric_measure": "Sayısal ölçü",
    "percentage_rate": "Yüzde veya oran", "currency_amount": "Para tutarı",
    "fact": "Olgu (Fact)", "reference": "Referans", "mapping": "Eşleştirme",
    "calculation": "Hesaplama", "assumption": "Varsayım", "KPI_report": "KPI Raporu",
    "unclassified": "Sınıflandırılmamış", "unknown": "Bilinmeyen", "grain": "Tane (Grain)",
    "fd_status": "Fonksiyonel bağımlılık (FD) durumu", "fd_violation_groups": "FD ihlal grupları",
    "fd_violation_rows": "FD ihlal satırları", "satisfied": "Sağlandı", "violations": "İhlal var",
    "unmatched": "Eşleşmeyen kayıt", "multiplicity": "Çokluk (Multiplicity)",
    "many_to_one": "Çoktan bire (N:1)", "one_to_many": "Birden çoğa (1:N)",
    "one_to_one": "Bire bir (1:1)", "many_to_many": "Çoktan çoğa (N:M)",
    "unavailable": "Kullanılamıyor", "evidence_score": "Kanıt skoru",
    "name_jaccard": "Ad Jaccard benzerliği", "semantic_match": "Semantik eşleşme",
    "concept_match": "Kavram eşleşmesi", "abstain": "Çekimser (Eşleştirilmedi)",
    "source_mapping": "Kaynak eşlemesi", "dimension_projection": "Boyut ayrıştırma adayı",
    "evaluated_candidate_checks": "Değerlendirilen aday kontrolleri",
    "comparison_budget_or_skips": "Bütçe veya atlanan karşılaştırmalar",
    "conflicting_units_or_terms": "Çakışan birim veya terimler",
    "currency_context": "Para birimi bağlamı",
    "Net_Earned_Premium": "Net Kazanılmış Prim (NEP)",
    "Net_Written_Premium": "Net Yazılan Prim (NWP)",
    "Gross_Earned_Premium": "Brüt Kazanılmış Prim (GEP)",
    "Paid_Claims": "Ödenen Hasarlar",
    "Incurred_Claims": "Gerçekleşen Hasarlar",
    "resolved_region_header_cells": "Çözülen bölge başlık hücreleri",
    "resolved_region_body_cells": "Çözülen bölge gövde hücreleri",
    "excluded_subtotal_footer_cells": "Hariç tutulan ara toplam / alt bilgi hücreleri",
    "unresolved_region_cells": "Çözümlenemeyen bölge hücreleri",
    "standalone_formula_cells": "Bölge dışı bağımsız formül hücreleri",
    "other_non_tabular_cells": "Diğer tablo dışı hücreler",
    "absent_body_positions": "Eksik (fiziksel olmayan) gövde konumları",
    "analytical_roundtrip": "Analitik SQL satır mutabakatı",
    "analytical_model_roundtrip": "Analitik model mutabakatı",
    "complete_eligible_rows": "Tam ve uygun satırlar",
    "observed_not_business_key": "Gözlemlendi (iş anahtarı kanıtı değildir)",
    "classification_and_row_grain_require_owner_confirmation": "Sınıflandırma ve satır tanesi iş sahibi onayı gerektirir",
    "heuristic_not_probability": "Sezgisel skor (olasılık değildir)",
    "different_type_grain_or_context": "Farklı tip, tane (grain) veya bağlam",
    "no_cross_currency_equivalence": "Para birimleri arası denklik varsayılmaz",
    "shared_strings_scoped": "Görünür hücrelere kısıtlı ortak metin sayısı",
    "shared_strings_scoped_visible_only": "Ortak metin havuzu yalnızca görünür korumasız hücrelerle sınırlandı",
    "visible_cells_only": "Yalnızca görünür korumasız hücreler",
})

METHODS = {
    "tr": (
        ("Kapsam ve gizlilik", "Takma adlar bu çalıştırma içindir. Rapor kurum içi bilgi içerebilir. "
         "Sabit terim eşleşmeleri, yalnızca statik KPI adayları üretir. Önbellek güncelliği ölçülmez."),
        ("Graf", "G=(V,E), kaynak→bağımlı. Ayrık SCC bileşenleri ve DAG'da en uzun yol kenar sayısıyla "
         "ölçülür. SCC ve topolojik dinamik programlama O(V+E). Çevrim veya boş graf için zincir N/A. "
         "Aralıklar hücrelere genişletilmez. Sayfa çevrimi adaydır, hücre SCC statik kenarlara dayanır."),
        ("Bölge ve eksik oranı", "Excel Table gövdesi veya ilk 32 satırdaki yoğun başlık ve bitişik yoğun "
         "satırlar. Eksik hücre, boş veya yalnız boşluk içeren metin: m/n. n=0 için N/A. Bilinmeyen "
         "değerlerin bulunduğu sütunda oran yayımlanmaz. Seyrek gövde dikdörtgeni belleğe açılmaz."),
        ("Benzersizlik ve tekrar", "Farklı boş olmayan / boş olmayan sayısı. Payda yoksa N/A. "
         "128 bit tür etiketli özetler ve bütçeli kümeler. Yinelenen ek satırlar yalnızca uygun tam "
         "satırlarda sayılır. Bütçe aşıldığında kısmi. Benzersizlik iş anahtarı kanıtı değildir."),
        ("Ortalama ve varyans", "Welford: δ=x−μ, μ←μ+δ/n, M₂←M₂+δ(x−μ). Örneklem varyansı M₂/(n−1); "
         "n<2 için N/A. 64 haneli Decimal, sonlu değer kontrolü ve 12 anlamlı haneli çıktı. "
         "Güncelleme O(1). Kimlik, tarih, karışık tür ve para birimi için sayısal özet bastırılır."),
        ("IQR ve MAD", "Tip 7 kuantili: h=(n−1)p, iki komşu arasında doğrusal geçiş. IQR=Q3−Q1. "
         "Sınırlar Q1−1,5×IQR ve Q3+1,5×IQR. MAD=medyan(|x−medyan(x)|). MAD>0 iken "
         "|0,67449(x−medyan)/MAD|>3,5 adaydır. MAD=0 veya boş kümede ilgili işaret N/A. "
         "Sınır sonrası sabit tohumlu rezervuar, sıralama O(k log k). Adaylar doğrulama gerektirir."),
        ("Hesap durumları", "Tam gözlem, belirtilen kapsamda tüm uygun gözlemleri ifade eder. "
         "Örneklem ölçümleri için gözlem sayısı örneklem boyutudur. Bütçe ve erişim eksikliği kısmi "
         "işaretlenir. Kaynak SHA-256 eşleşmesi ölçülen kaynak bütünlüğünü gösterir."),
    ),
    "en": (
        ("Scope and disclosure", "Aliases are specific to this run. Reports may contain internal information. "
         "Rule-based matches yield static KPI candidates. Cache freshness is unknown."),
        ("Graph", "G=(V,E), source to dependent. SCC and topological longest path are O(V+E). "
         "Path length counts edges. Empty or cyclic graphs have no DAG path result. Ranges are kept "
         "unexpanded. Sheet SCCs are candidates. Cell SCCs reflect resolved static edges."),
        ("Regions and missingness", "Excel Table body or a dense header among the first 32 scanned rows "
         "and a contiguous dense body. Absent cells, blanks and whitespace-only text count as missing. "
         "Rate is m/n. Empty and unknown denominators return N/A. Sparse gaps are counted arithmetically."),
        ("Distinctness and duplicates", "Distinct nonblank count divided by nonblank count. Empty denominator "
         "returns N/A. Bounded sets use typed 128-bit fingerprints. Duplicates count repeated eligible "
         "complete rows after the first occurrence. Budget exhaustion gives partial coverage."),
        ("Mean and variance", "Welford updates δ=x−μ, μ←μ+δ/n, M₂←M₂+δ(x−μ). Sample variance is "
         "M₂/(n−1), N/A for n<2. O(1) update, 64-digit Decimal, finite input, 12 significant output digits. "
         "Identifier, date, mixed and currency series have suppressed numeric summaries."),
        ("IQR and MAD", "Type 7 interpolates at h=(n−1)p. IQR=Q3−Q1, flags outside Q1−1.5 IQR and Q3+1.5 IQR. "
         "MAD=median(|x−median(x)|). For MAD>0, flag an absolute scaled score above 3.5 "
         "using factor 0.67449. Empty data and MAD=0 yield N/A where applicable. "
         "Fixed-seed reservoir above the cap, O(k log k) sorting. Review anomaly candidates."),
        ("Calculation states", "Exact refers to full observation within the stated scope. "
         "Sampled observations count the sample. Partial marks coverage gaps. "
         "Matching source SHA-256 digests provide the measured integrity check."),
    ),
}

CSS = """*{box-sizing:border-box}body{margin:0;background:#f1f5f8;color:#142333;
font:15px/1.55 system-ui,Segoe UI,sans-serif}header{background:#102838;color:white;padding:1.8rem max(5%,1rem)}
h1,h2,h3{margin:0 0 .65rem;line-height:1.2}h1{font-size:2.1rem}h3{font-size:1.05rem;color:#102838}p{margin:.5rem 0}
main{max-width:1180px;margin:auto;padding:1.2rem 3vw 4rem}nav{display:flex;flex-wrap:wrap;gap:.45rem;
padding:.85rem 0}nav a{background:#e0eaee;color:#103a4a;padding:.25rem .65rem;border-radius:4px;text-decoration:none}
section{background:white;border:1px solid #dae5ea;border-radius:9px;padding:1rem;margin:1rem 0}
.wrap{overflow:auto}table{width:100%;border-collapse:collapse}th,td{text-align:left;
vertical-align:top;padding:.5rem .6rem;border-bottom:1px solid #e2eaee}th{background:#143447;color:white}
tbody tr:nth-child(even){background:#f8fbfc}
td:nth-child(3),td:nth-child(5){font-variant-numeric:tabular-nums}td:nth-child(6){min-width:15rem}
a:focus,summary:focus,*:focus-visible{outline:2px solid #067477;outline-offset:2px}
.skip-link{position:absolute;left:-9999px;top:0;background:#102838;color:#fff;padding:.4rem .8rem;z-index:10}
.skip-link:focus{left:1rem;top:1rem}
summary{cursor:pointer;font-weight:600;margin:.6rem 0}.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(10.5rem,1fr));gap:.7rem;margin:.6rem 0}
.kpis div{background:#e9f1f4;padding:.6rem .8rem;border-left:3px solid #187383;border-radius:4px}
.kpis b{display:block;font-size:1.2rem;color:#102838}
.exec-panel{border-left:4px solid #143447}.lim-box{background:#f5f8fa;border:1px solid #d5e2e8;border-radius:6px;padding:.7rem .9rem;margin:.7rem 0}
.rec-list{list-style:none;padding:0;margin:.6rem 0;display:grid;gap:.55rem}
.rec-item{background:#f8fbfc;border:1px solid #d5e2e8;border-left:3px solid #187383;border-radius:6px;padding:.55rem .8rem}
.rec-item[data-prio="high"]{border-left-color:#b43c24;background:#fff8f6}
.rec-item[data-prio="ready"]{border-left-color:#157347;background:#f3fbf6}
.rec-item[data-prio="medium"]{border-left-color:#b96b17;background:#fffbf3}
.rec-badge{display:inline-block;font-size:.75rem;font-weight:700;text-transform:uppercase;padding:.1rem .45rem;border-radius:999px;background:#e0eaee;color:#102838;margin-right:.45rem}
figure{margin:.8rem 0}figcaption{font-size:.9rem;color:#374f5e;margin-top:.35rem}
svg{max-width:100%;height:auto;display:block;margin:.4rem 0}
.notice{background:#ffedcb;color:#502b07;padding:.6rem .9rem;border-left:3px solid #ad5b1b;border-radius:4px}
.section-note{color:#374f5e}.matrix td:nth-child(n+4){font-variant-numeric:tabular-nums}
@media print{body{background:white}nav,.skip-link{display:none}section{break-inside:avoid}svg{max-height:110mm}}"""


def human(key, lang):
    if not isinstance(key, str):
        return key
    if key.startswith("function_"):
        return key.removeprefix("function_")
    if lang == "tr":
        return TR.get(key, key.replace("_", " "))
    return key.replace("_", " ") if re.fullmatch(r"[a-z]+(?:_[a-z]+)+", key) else key


def report_rows(result, lang):
    for section in result.sections:
        metrics = list(result.rows.get(section, ()))
        if section == "Summary":
            metrics = [
                Metric("Workbook", "version", __version__, n=1),
                Metric("Workbook", "mode", result.mode, n=1),
                Metric("Workbook", "analysis_status", "partial" if result.partial else "complete", n=1),
                Metric("Workbook", "integrity", result.integrity, n=2),
                Metric("Workbook", "seconds", round(result.seconds, 3), n=1),
                Metric("Workbook", "report_policy", result.report_policy, n=1),
                Metric("Workbook", "resource_profile", result.resource_profile, n=1),
                *metrics,
            ]
        elif section == "Methodology":
            metrics.extend(Metric("Workbook", title, None, "reference", None, note)
                           for title, note in METHODS[lang])
            if section in result.sections and "Regions" in result.sections:
                metrics.extend(Metric("Workbook", title, None, "reference", None, note)
                               for title, note in V2_METHODS[lang])
            floor = result.limits.min_group
            note = (f"Sütun istatistikleri ve ilgili alt gruplar için asgari gözlem eşiği {floor}."
                    if lang == "tr" else f"Column statistics and applicable subgroups use a minimum of {floor}.")
            metrics.append(Metric("Workbook", "Privacy threshold", floor, "reference", None, note))
        elif section == "Audit Limits":
            metrics.extend(Metric("Workbook", item.name, getattr(result.limits, item.name), "configured")
                           for item in fields(result.limits))
            metrics.extend(Metric("Workbook", code, None, "partial", None, code)
                           for code in sorted(result.partial))
        if not metrics:
            metrics = [Metric("Workbook", "not_run", None, "not_available")]
        yield section, [
            (display_alias(result, m.scope, lang), human(m.label, lang), human(m.value, lang), human(m.state, lang),
             m.n, human(m.note, lang) or None) for m in metrics
        ]


def display_alias(result, scope, lang):
    return " → ".join(f"{part} · {result.aliases[part]}" if part in result.aliases
                      else human(part, lang) for part in scope.split(" → "))


def profile_summary(result, lang):
    groups = {}
    for metric in result.rows.get("Data Profile", []):
        if re.fullmatch(r"S\d+/T\d+/C\d+", metric.scope):
            groups.setdefault(metric.scope, {})[metric.label] = metric
    if not groups:
        return (), []
    by_alias = {column.alias: (region, column) for region in result.regions for column in region.columns}
    headers = (("Sütun", "Tip", "Bölge satırı", "Gözlem kapsamı") if lang == "tr" else
               ("Column", "Type", "Region rows", "Observation coverage"))
    for key in PROFILE_KEYS:
        headers += (human(key, lang), f"{human(key, lang)} / {HEADERS[lang][3]}")
    rows = []
    for alias, items in groups.items():
        region, column = by_alias[alias]
        row = [display_alias(result, alias, lang), human(column.role, lang), region.rows,
               human(region.coverage, lang)]
        for key in PROFILE_KEYS:
            metric = items.get(key)
            row.extend((metric.value if metric else None,
                        human(metric.state if metric else "not_available", lang)))
        rows.append(tuple(row))
    return headers, rows


def table_html(output, headers, rows, css_class=""):
    output.write(f'<div class="wrap"><table class="{css_class}"><thead><tr>')
    for heading in headers:
        output.write(f'<th scope="col">{escape(heading)}</th>')
    output.write("</tr></thead><tbody>")
    for row in rows:
        output.write("<tr>" + "".join(f"<td>{escape(str(value)) if value is not None else '—'}</td>"
                                       for value in row) + "</tr>")
    output.write("</tbody></table></div>")


def svg_diagram(output, result, pairs, label, identifier, lang, roles=None):
    all_pairs = sorted(set(pairs))
    if not all_pairs:
        return
    all_nodes = sorted({node for pair in all_pairs for node in pair})
    nodes = all_nodes[:12]
    selected = [pair for pair in all_pairs if all(node in nodes for node in pair)][:22]
    height = 46 + ((len(nodes) + 2) // 3) * 92
    positions = {node: (24 + (i % 3) * 255, 22 + (i // 3) * 92) for i, node in enumerate(nodes)}
    desc = (f"{len(all_nodes)} düğüm ve {len(all_pairs)} bağlantı" if lang == "tr"
            else f"{len(all_nodes)} nodes and {len(all_pairs)} edges")
    output.write(f'<figure><svg role="img" aria-label="{escape(label, quote=True)}" '
                 f'viewBox="0 0 790 {height}" xmlns="http://www.w3.org/2000/svg">'
                 f'<title>{escape(label)}</title><desc>{escape(desc)}</desc>')
    output.write(f'<defs><marker id="{identifier}" viewBox="0 0 10 10" refX="8" refY="5" '
                 'markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
                 '<path d="M0 0 L10 5 L0 10Z" fill="#217788"/></marker></defs>')
    for a, b in selected:
        x1, y1 = positions[a]
        x2, y2 = positions[b]
        if y1 == y2:
            start, end = (x1 + 210, x2) if x1 < x2 else (x1, x2 + 210)
            cx = (start + end) / 2
            cy = y1 + (22 if abs(x2 - x1) <= 260 else -6)
            path = f"M{start} {y1 + 22} Q{cx:.0f} {cy:.0f} {end} {y2 + 22}"
        else:
            start, end = (y1 + 46, y2) if y1 < y2 else (y1, y2 + 46)
            mid_y = (start + end) / 2
            path = f"M{x1 + 105} {start} C{x1 + 105} {mid_y:.0f} {x2 + 105} {mid_y:.0f} {x2 + 105} {end}"
        output.write(f'<path d="{path}" fill="none" stroke="#217788" stroke-width="2" '
                     f'marker-end="url(#{identifier})"/>')
    for node, (x, y) in positions.items():
        name = display_alias(result, node, lang)
        shown = name if len(name) <= 24 else name[:23] + "…"
        role_txt = f" [{human(roles[node], lang)}]" if roles and node in roles else ""
        shown_role = role_txt if len(role_txt) <= 26 else role_txt[:25] + "…"
        output.write(f'<rect x="{x}" y="{y}" width="210" height="46" rx="6" fill="#e6f0f3" stroke="#4f7c8a"/>'
                     f'<text x="{x + 10}" y="{y + 20}" font-size="13" font-weight="600" fill="#102838">'
                     f'<title>{escape(name + role_txt)}</title>{escape(shown)}</text>')
        if shown_role:
            output.write(f'<text x="{x + 10}" y="{y + 37}" font-size="11" fill="#374f5e">{escape(shown_role)}</text>')
    output.write("</svg>")
    preview_edges = "; ".join(f"{display_alias(result, a, lang)} → {display_alias(result, b, lang)}" for a, b in selected[:6])
    cap = (f"{label}: {desc}. Örnek bağlantılar: {preview_edges}" if lang == "tr"
           else f"{label}: {desc}. Sample edges: {preview_edges}")
    output.write(f'<figcaption>{escape(cap)}</figcaption></figure>')
    if len(selected) != len(all_pairs):
        omitted = len(all_pairs) - len(selected)
        note = f"Gösterilmeyen bağlantı {omitted}" if lang == "tr" else f"Edges omitted from diagram {omitted}"
        output.write(f'<p class="section-note">{escape(note)}</p>')


def as_is_diagram(output, result, lang):
    resolved = [r for r in result.regions if r.resolved]
    if not resolved:
        return
    pairs = [(r.sheet, r.alias) for r in resolved]
    roles = {r.alias: f"{r.role} ({r.rows})" for r in resolved}
    title = "Mevcut mimari bölge haritası" if lang == "tr" else "AS-IS region architecture map"
    svg_diagram(output, result, pairs, title, "asis-arrow", lang, roles=roles)


def write_exec_summary(output, result, lang, advanced):
    from .version import BUILD_IDENTITY, PRODUCT_VERSION
    panel_label = "Yönetici Özeti" if lang == "tr" else "Executive Summary"
    output.write(f'<section class="exec-panel" aria-label="{escape(panel_label, quote=True)}">'
                 f'<h2>{escape(panel_label)}</h2><div class="kpis">')
    scanned = next((m.value for m in result.rows["Summary"] if m.label == "scanned_cells"), "—")
    findings = result.rows.get("Findings", [])
    cards = [
        ("mode", human(result.mode, lang)),
        ("analysis_status", human("partial" if result.partial else "complete", lang)),
        ("integrity", human(result.integrity, lang)),
        ("report_policy", human(result.report_policy, lang)),
        ("scanned_cells", scanned),
        ("Findings" if lang == "en" else "Bulgular", len(findings)),
    ]
    if advanced:
        cards.insert(4, ("regions" if lang == "en" else "Bölge sayısı", len(result.regions)))
        cards.insert(5, ("possible_fk", len(result.joins)))
    for key, val in cards:
        lbl = human(key, lang) if key not in ("Bulgular", "Bölge sayısı", "Findings") else key
        output.write(f'<div>{escape(str(lbl))}<b>{escape(str(val))}</b></div>')
    output.write("</div>")
    resolved_cnt = sum(1 for r in result.regions if r.resolved)
    unresolved_cnt = sum(1 for r in result.regions if not r.resolved)
    sampled_cnt = sum(1 for r in result.regions if r.resolved and getattr(r, "coverage", "") == "sampled")
    partial_note = ", ".join(sorted(result.partial)) if result.partial else ("Yok" if lang == "tr" else "None")
    if lang == "tr":
        exec_scope = (
            f"Sürüm {PRODUCT_VERSION} ({BUILD_IDENTITY}). Analiz tamamlanması veri veya iş kuralı onayı anlamına gelmez: "
            f"Çözümlenen bölge={resolved_cnt}, çözümlenemeyen={unresolved_cnt}, örneklemli={sampled_cnt}, "
            f"kısmi bayraklar=[{partial_note}]. Kısıtlı/gizli alanlar asla okunmaz."
        )
    else:
        exec_scope = (
            f"Release {PRODUCT_VERSION} ({BUILD_IDENTITY}). Analysis completion does not imply data validity or business approval: "
            f"Resolved regions={resolved_cnt}, unresolved={unresolved_cnt}, sampled={sampled_cnt}, "
            f"partial flags=[{partial_note}]. Restricted/hidden areas remain unreadable."
        )
    output.write(f'<p class="section-note">{escape(exec_scope)}</p>')
    if findings:
        sub = "Öncelikli Bulgular" if lang == "tr" else "Priority Findings"
        output.write(f"<h3>{escape(sub)}</h3>")
        top_rows = [
            (display_alias(result, m.scope, lang), human(m.label, lang), human(m.value, lang),
             human(m.state, lang), m.n, human(m.note, lang) or None)
            for m in findings[:8]
        ]
        table_html(output, HEADERS[lang], top_rows)
    if advanced and result.coverage:
        cov = result.coverage
        cov_title = "Kapsam ve Denetim Sınırları Özeti" if lang == "tr" else "Coverage & Limitations Summary"
        if lang == "tr":
            cov_line = (
                f"Taranan hücre: {cov.get('total_scanned_cells', 0)} · "
                f"Çözülen başlık/gövde: {cov.get('resolved_region_header_cells', 0)} / {cov.get('resolved_region_body_cells', 0)} · "
                f"Hariç tutulan alt bilgi/toplam: {cov.get('excluded_subtotal_footer_cells', 0)} · "
                f"Bağımsız formül: {cov.get('standalone_formula_cells', 0)} · "
                f"Eksik gövde konumu: {cov.get('absent_body_positions', 0)}. "
                "Seçili bölge aktarımı tüm çalışma kitabının tam yeniden inşası değildir."
            )
        else:
            cov_line = (
                f"Scanned cells: {cov.get('total_scanned_cells', 0)} · "
                f"Resolved header/body: {cov.get('resolved_region_header_cells', 0)} / {cov.get('resolved_region_body_cells', 0)} · "
                f"Excluded subtotals/footers: {cov.get('excluded_subtotal_footer_cells', 0)} · "
                f"Standalone formulas: {cov.get('standalone_formula_cells', 0)} · "
                f"Absent body positions: {cov.get('absent_body_positions', 0)}. "
                "A selected-region pass is not full workbook reconstruction."
            )
        output.write(f'<div class="lim-box"><strong>{escape(cov_title)}:</strong> {escape(cov_line)}</div>')
    recs = build_recommendations(result, lang)
    if recs:
        rec_title = "Önerilen Eylemler ve Yol Haritası" if lang == "tr" else "Actionable Recommendations & Roadmap"
        prio_labels = {
            "tr": {"high": "Öncelikli", "ready": "Hazır", "medium": "İyileştirme", "info": "Bilgi"},
            "en": {"high": "Priority", "ready": "Ready", "medium": "Improve", "info": "Info"},
        }[lang]
        output.write(f'<h3>{escape(rec_title)}</h3><ul class="rec-list">')
        for rec in recs:
            badge = prio_labels.get(rec["priority"], rec["priority"])
            output.write(
                f'<li class="rec-item" data-prio="{escape(rec["priority"], quote=True)}">'
                f'<span class="rec-badge">{escape(badge)}</span>'
                f'<strong>{escape(rec["category"])} — {escape(rec["title"])}:</strong> '
                f'{escape(rec["detail"])} <em>{escape(rec["next_step"])}</em></li>'
            )
        output.write("</ul>")
    output.write("</section>")


def write_html(path, result, lang):
    advanced = "Regions" in result.sections
    names = SECTION_TR + (ARCH_TR if advanced else ()) if lang == "tr" else result.sections
    title = "ExcelLens · Çalışma kitabı denetimi" if lang == "tr" else "ExcelLens · Workbook audit"
    status = human("partial" if result.partial else "complete", lang)
    skip_txt = "İçeriğe atla" if lang == "tr" else "Skip to audit sections"
    with path.open("x", encoding="utf-8", newline="\n") as output:
        output.write(f"""<!DOCTYPE html><html lang="{lang}"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{escape(title)}</title><style>{CSS}</style>
<body><a class="skip-link" href="#section-0">{escape(skip_txt)}</a>
<header><h1>{escape(title)}</h1><p>{escape(human(result.mode, lang))} · {escape(status)} · {escape(human(result.report_policy, lang))}</p></header><main>""")
        if result.report_policy == "internal":
            note = ("Bu rapor izinli kaynak adlarını içerir. Kurum içi erişim kuralları geçerlidir."
                    if lang == "tr" else "This report contains authorized source names. Internal access rules apply.")
            output.write(f'<p class="notice">{escape(note)}</p>')
        if result.partial:
            note = ("Kısmi kapsam. Nedenleri Denetim Sınırları bölümünde inceleyin." if lang == "tr" else
                    "Partial coverage. See Audit Limits for the specific reasons.")
            output.write(f'<p class="notice">{escape(note)}</p>')
        write_exec_summary(output, result, lang, advanced)
        output.write("<nav aria-label=\"Sections\">")
        for i, title in enumerate(names):
            output.write(f'<a href="#section-{i}">{escape(title)}</a>')
        output.write("</nav>")
        for i, (section, rows) in enumerate(report_rows(result, lang)):
            output.write(f'<section id="section-{i}"><h2>{escape(names[i])}</h2>')
            if advanced and section == "Dependencies":
                pairs = [(m.scope, m.value) for m in result.rows[section] if m.label == "source_to_dependent"]
                svg_diagram(output, result, pairs, names[i], "sheet-arrow", lang)
            if advanced and section == "AS-IS":
                if getattr(result, "schema_advice", None) is not None:
                    from .v2.schema_advisor import render_as_is_svg
                    svg_txt = render_as_is_svg(result, result.schema_advice, lang)
                    if svg_txt:
                        output.write(f'<figure>{svg_txt}</figure>')
                else:
                    as_is_diagram(output, result, lang)
            if advanced and section == "TO-BE":
                if getattr(result, "schema_advice", None) is not None and result.schema_advice.tables:
                    from .v2.schema_advisor import render_to_be_svg
                    svg_txt = render_to_be_svg(result, result.schema_advice, lang)
                    if svg_txt:
                        output.write(f'<figure>{svg_txt}</figure>')
                else:
                    pairs = [(a.rsplit("/", 1)[0], b.rsplit("/", 1)[0]) for a, b in result.joins]
                    roles = {r.alias: f"{r.role} ({r.rows})" for r in result.regions if r.resolved}
                    svg_diagram(output, result, pairs, names[i], "erd-arrow", lang, roles=roles)
            if advanced and section == "Data Profile":
                headings, summary = profile_summary(result, lang)
                if summary:
                    table_html(output, headings, summary, "matrix")
                    output.write("<details><summary>" + ("Ölçüm ayrıntısı" if lang == "tr" else "Metric details")
                                 + "</summary>")
                    table_html(output, HEADERS[lang], rows)
                    output.write("</details></section>")
                    continue
            if advanced and section in ("Methodology", "Audit Limits") and len(rows) > 10:
                output.write("<details><summary>" + ("Ayrıntılar" if lang == "tr" else "Details") + "</summary>")
                table_html(output, HEADERS[lang], rows)
                output.write("</details>")
            else:
                table_html(output, HEADERS[lang], rows)
            output.write("</section>")
        output.write("</main></body></html>")


def literal(cell, value):
    if isinstance(value, str):
        value = re.sub(r"[\x00-\x08\x0b-\x0c\x0e-\x1f]", "", value)
        cell.value = value
        cell.data_type = "s"
    else:
        cell.value = value


def xlsx_available():
    try:
        import openpyxl
        return openpyxl is not None
    except ImportError:
        return False


def write_xlsx(path, result, lang):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    workbook.remove(workbook.active)
    workbook.properties.creator = "ExcelLens"
    workbook.properties.title = "ExcelLens Audit"
    try:
        sections = []
        for section, rows in report_rows(result, lang):
            headings = HEADERS[lang]
            widths = (25, 39, 45, 29, 16, 67)
            if section == "Data Profile" and "Regions" in result.sections:
                columns, summary = profile_summary(result, lang)
                if summary:
                    sections.append((section, columns, summary, (30, 24, 15, 24, *(17, 24)*6)))
                    section = "Profile Detail"
            sections.append((section, headings, rows, widths))
        for section, headings, rows, widths in sections:
            sheet = workbook.create_sheet(section)
            sheet.freeze_panes = "B2"
            sheet.sheet_view.showGridLines = False
            for index, width in enumerate(widths, 1):
                sheet.column_dimensions[get_column_letter(index)].width = width
            for row_id, values in enumerate((headings, *rows), 1):
                line_height = 1
                for col_id, value in enumerate(values, 1):
                    cell = sheet.cell(row_id, col_id)
                    literal(cell, value)
                    cell.alignment = Alignment(vertical="top", wrap_text=True)
                    if row_id == 1:
                        cell.font = Font(bold=True, color="FFFFFF")
                        cell.fill = PatternFill("solid", fgColor="143447")
                    elif row_id % 2 == 0:
                        cell.fill = PatternFill("solid", fgColor="EAF1F5")
                    if isinstance(value, str):
                        width = max(10, widths[col_id-1]-3)
                        line_height = max(line_height, (len(value)+width-1)//width + (len(value) > width))
                sheet.row_dimensions[row_id].height = min(180, 16 * line_height + 5)
            sheet.auto_filter.ref = f"A1:{get_column_letter(len(headings))}{sheet.max_row}"
        with path.open("xb") as stream:
            workbook.save(stream)
    finally:
        workbook.close()


def publish(output: Path, result: AnalysisResult, formats: tuple, lang: str,
            verify: Callable, report_id=None, prepare=None, seal=None):
    local_path(output)
    report_id = report_id or f"ExcelLens-{uuid4().hex}"
    if not re.fullmatch(r"ExcelLens-[a-f0-9]{32}", report_id):
        raise AuditError("output_collision", 5)
    target = output / report_id
    if target.exists():
        raise AuditError("output_collision", 5)
    with TemporaryDirectory(dir=output, prefix=".excel-lens-") as staging:
        stage = Path(staging)
        result.integrity = "verified"
        try:
            local_path(stage)
            if prepare:
                prepare(stage)
            for kind in formats:
                writer = write_html if kind == "html" else write_xlsx
                writer(stage / f"report.{kind}", result, lang)
            if seal:
                seal(stage)
            verify()
            local_path(output)
            if target.exists():
                raise AuditError("output_collision", 5)
            os.rename(stage, target)
        except BaseException:
            result.integrity = "invalid"
            raise
    return target
