# Değişiklikler

## 3.3.0 (P04 — Performance Recovery & Universal Data Intelligence)

- **Öncelik Sıfır Performans Kurtarma ve Tanılama (`src/explorer/session.py`, `worker.py`, `scanner.py`, `resources.py`, `ui/main_window.py`, `ui/worksheet_view.py`, `ui/settings_dialog.py`)**: `WorkbookSession` başlatması ve tekil değer (distinct) toplama tamamen GUI iş parçacığı dışına taşındı; çift şeritli okuyucu izolasyonu (`borrow_reader`), nesil kimliği (`session_gen`), bloklamayan oturum kapatma (`request_close`), işbirlikçi GIL bırakma, 150ms görünürlük duyarlı birleştirilmiş arayüz güncellemeleri ve Ayarlar'da yerel **Performans Tanıları** sekmesi (tahmini önbellek RAM vs ölçülen RSS) eklendi.
- **Paylaşımlı Gözlem ve Evrensel Veri Yorumlama (`src/explorer/interpretation.py`, `session.py`)**: `CellObservation` ve `RegionDataset` sözleşmeleri üzerinden 7 analitik projeksiyon (`typed_table`, `key_value`, `matrix_preserving`, `unpivoted_long`, `transposed_table`, `formula_dependency_dataset`, `canonical_coordinates`) ve kullanıcı geçersiz kılma kontrolleri eklendi.
- **Uyarlanabilir İstatistiksel ve İlişkisel Zekâ (`src/explorer/statistics.py`, `relational.py`, `ui/data_studio_charts.py`)**: Sayısal kararlı Welford özetleri, histogram/kutu grafiği, kategorik entropi, zamansal aralık/boşluk analizi, metin örüntüleri, çok değişkenli Pearson/Spearman/eksiklik/Cramér's V/dağılım grafiği, tekil/bileşik anahtar adayları, değer kümesi kapsama bağımlılıkları, birleştirme çokluk uyarıları, sınırlı fonksiyonel bağımlılıklar ve etkileşimli ERD diyagramı eklendi.
- **Tahribatsız Dönüştürme, 4 Modlu Akıllı Dışa Aktarım ve Salt Okunur SQL Gezgini (`src/explorer/transforms.py`, `export_modes.py`, `sql_explorer.py`, `ui/data_studio_view.py`, `ui/sql_explorer_widget.py`)**: Geri alma/yineleme destekli 13 adımlı dönüşüm hattı; **Kanonik**, **Analitik**, **İlişkisel** ve **İçgörü** dışa aktarım modları; SQLite authorizer + isteğe bağlı sertleştirilmiş DuckDB destekli salt okunur **SQL Gezgini** ve **Sağlık Skoru v1.1.0** (`src/explorer/health.py`) entegrasyonu tamamlandı.

## 3.2.1 (P03-POLISH — Precision Bento & Architecture X-Ray)

- **Precision Bento Tasarım Sistemi ve Yerel Simgeler (`src/explorer/ui/theme.py`, `icons.py`)**: Tek merkezli **Glacier (Açık)** ve **Midnight (Koyu)** renk belirteçleri, modern ince kaydırma çubukları, stillendirilmiş açılır listeler/menüler ve saf Python `QPainter` vektör simge seti eklendi.
- **Tek Ekranlı Yönetici Genel Bakışı ve Çekmeceler (`src/explorer/ui/overview_view.py`, `findings_view.py`)**: Dış kaydırma çubuğu olmayan 12 sütunlu duyarlı Genel Bakış, yapılandırılmış Formül/Mimari kartları ve tam aranabilir **Bulgular** ile **Sağlık Skoru Yöntem/Danışman** çekmeceleri eklendi.
- **Otomatik Mimari X-Ray ve Birleşik SVG/PNG Çıktısı (`src/explorer/xray.py`, `ui/xray_view.py`, `scanner.py`)**: Sayfa açılır açılmaz yapısal bölgeleri, başlık şeritlerini, formül yoğunluğunu, hataları/önbelleksiz formülleri ve incelenmemiş taralı sınırları gösteren varsayılan **Mimari (Otomatik)** görünümü; orantılı sınırlı eksen dönüşümü (`XRayTransform`), eksen cetvelleri (A, B, C / satır numaraları), bölge odaklı yaklaşma, senkron **Mimari Mini Harita** ve uyumlu SVG/PNG dışa aktarımı eklendi.
- **Tam Türkçe Yerelleştirme ve Bağlamsal Denetçi (`src/explorer/i18n.py`, `main_window.py`, `dependencies_view.py`, `data_studio_view.py`)**: Ham enum/İngilizce sızıntıları temizlendi; Genel Bakış'ta otomatik gizlenen bağlamsal denetçi, daraltılabilir yan panel ve kompakt üst/araç çubukları uygulandı.
- **Tahribatsız Keşif Çalışma Görünümü ve Yalnızca Değer XLSX Dışa Aktarımı (`src/explorer/working_view.py`, `export.py`, `ui/worksheet_view.py`, `extract_dialog.py`)**: Özgün Excel satır numaralarını koruyan sütun sıralama, metin/sayı/tarih/durum/tekil-değer filtreleme, sütun gizleme, Özgün/Çalışma görünümü geçişi ve `_Provenance` sayfalı **Yalnızca Değer XLSX** dahil CSV/SQLite/DuckDB dışa aktarımı eklendi.

## 3.2.0 (Stabilization & Universal Discovery)

- **Paylaşımlı Oturum ve Uyarlanabilir Kaynak Yöneticisi (`src/explorer/session.py`, `resources.py`)**: Tek salt-okunur `WorkbookSession`, P04 gözlem kontratı (`CellObservation`), sınırlı LRU sayfa/gözlem/X-Ray/AST önbellekleri, dize paylaşımı, isteğe bağlı yalıtılmış geçici disk önbelleği (`TempSessionStore`) ve terk edilmiş oturum temizliği eklendi.
- **Aşamalı Tarama ve Evrensel Mekanik Tarayıcı (`src/explorer/scanner.py`, `discovery.py`)**: Quick Scan, etkileşimli işlemlere yol veren Adaptive Scan ve seyrek uzak bölgeleri destekleyen Deep Scan eklendi; sıfır / boş / boş metin / yer tutucu / Excel hatası / eksik önbellek ayrımı korundu. Bağlı bileşenler, boşluk/yoğunluk/stil geçişleri ile gelişmiş bölge keşfi ve oturum bazlı **Manuel Bölgeler** eklendi.
- **Pivot ve Evrensel Nesne Zekâsı (`src/explorer/objects.py`)**: `pivotCacheRecords` okunmadan statik Pivot satır/sütun/filtre/değer/gruplama/hesaplanmış alan ve yenileme üstverisi çıkarımı; grafik seri referansları (`<c:f>`), koşullu biçimlendirme, veri doğrulama, yorumlar, Power Query ve statik VBA envanteri ile OOXML paket ayak izi analizi eklendi.
- **Formül AST ve Deterministik Açıklamalar (`src/explorer/formula_ast.py`)**: Sınırlı özyinelemeli AST ayrıştırıcı, referans sabitleme/geniş aralık/yedekli hesaplama göstergeleri ve yerel EN/TR deterministik sözdizimsel formül açıklamaları eklendi.
- **Workbook X-Ray ve Çizge Zekâsı (`src/explorer/xray.py`, `ui/xray_view.py`, `intelligence.py`, `ui/dependencies_view.py`)**: 12 katmanlı seyrek-karo X-Ray çalışma alanı, taranmamış alan taraması, daraltılabilir Explorer mini önizlemesi, Dependency Path Finder, Brandes arasındalık darboğaz analizi, sunum modu ve PNG/SVG dışa aktarma eklendi.
- **Mimari Zekâ, Sağlık Skoru ve Evrensel Arama (`src/explorer/health.py`, `search.py`, `ui/search_dialog.py`, `ui/settings_dialog.py`)**: Açıklanabilir 0–100 Yapısal Sağlık Skoru + İyileştirme Danışmanı, `Ctrl+F` artımlı Evrensel Arama ve Gelişmiş Kaynak Ayarları iletişim kutusu eklendi; 5 ana çalışma alanına (**Genel Bakış**, **Keşif**, **X-Ray**, **Bağımlılıklar**, **Veri Stüdyosu**) geçildi.
- **Kurulum ve Paketleme (`Install.ps1`, `tools/build_pilot.py`, `tools/build_txt_distribution.py`)**: Tek komutluk çevrimdışı `.\Install.ps1` kurucusu eklendi; kullanıcı paketlerinden geliştirici/test dosyaları arındırıldı.

## 3.1.0 (Workbook Intelligence — Nihai Sürüm)

- **Birleşik Bağımlılık ve Köken Zekâsı (`src/explorer/intelligence.py`, `models.py`, `discovery.py`, `formulas.py`)**: Tüm görünümler için ortak `WorkbookIntelligence` modeli eklendi; kullanıcıya dönük akış **Öncül → Bağımlı (Precedent → Dependent)** yönünde standartlaştırıldı. Harici çalışma kitabı kimlikleri, adlandırılmış aralıklar, yapılandırılmış tablo referansları, tam satır/sütun aralıkları ve paylaşımlı formüller kompakt biçimde çözümlendi; oturum sırasında kaynak dosya değişim kontrolü (`source_changed`) eklendi.
- **Etkileşimli Bağımlılık Çalışma Alanı (`src/explorer/ui/dependencies_view.py`)**: 4 entegre alt görünüm oluşturuldu:
  - **Kitap Haritası (Workbook Map)**: Sol-sağ hiyerarşik düzen, SCC döngü grupları, kategori renkleri, yakınlaştırma/kaydırma/arama/filtreleme, açık kenar sınırı bildirimi ve çizge kuramı metrikleri (derece, ağırlıklı referans, en uzun zincir, alt akış erişimi).
  - **Formül Kökeni (Formula Lineage)**: Odaklı hücre köken grafiği, **"Buna ne bağlı? (What depends on this?)"** arka plan ters taraması ve doğrulanmış hücre döngüsü tespiti.
  - **Dış Bağlantılar (External Links)**: OOXML `externalLink`, veri bağlantıları, Power Query ve dış köprülerin yol maskelemeli statik görünümü.
  - **Bağımlılık Matrisi (Dependency Matrix)**: Sanal `QTableView` ısı haritası (`0` / `?` / `🔒` ayrımı ve doğrudan kanıta atlama).
- **Formül Denetçisi, Genel Bakış ve Kapsam Şeffaflığı (`overview_view.py`, `worksheet_view.py`, `findings_view.py`, `main_window.py`, `worker.py`)**: Hücre denetçisine fonksiyonlar, iç içe derinlik, tıklanabilir doğrudan öncüller ve **Kökeni İncele (Explore Lineage)** eklendi; büyük sayfalar için **"Daha Derin İncele (Inspect Further)"** ve bulgulardan kanıta çift tıkla geçiş sağlandı.
- **Dışa Aktarma Güvenliği (`src/explorer/export.py`, `extract_dialog.py`)**: Satırlar tam bellek birikimi yerine akışlı kümeler halinde yazıldı; kaynak-hedef çakışması engellendi; mevcut SQLite/DuckDB/CSV hedefleri için açık onay zorunlu kılındı; aşamalı atomik yazım (`os.replace`) ve CSV formül ön eki (`=`, `+`, `-`, `@`) koruması eklendi.

## 3.0.0 (Workbook Explorer — PySide6 Essentials)

- **ExcelLens 3.0 — Workbook Explorer (`src/explorer/`)**: Uygulama tek bir net amaç etrafında yeniden kuruldu: Microsoft Excel açmadan büyük ve karmaşık `.xlsx`/`.xlsm` çalışma kitaplarını sürükle-bırak ile anında keşfetmek.
- **Modern Yerel Masaüstü Arayüzü (`PySide6-Essentials`, `src/explorer/ui/`)**: Sürükle-bırak açılış ekranı, Türkçe/İngilizce dil geçişi, Açık/Koyu kurumsal tema, sol sayfa gezgini, 4 ana görünüm (**Overview**, **Worksheets**, **Dependencies**, **Findings**), sağ hücre/sayfa denetçisi ve bağlamsal **Veri Çıkar (Extract Data)** iletişim kutusu eklendi.
- **Güvenilir Dosya Erişimi & Kurumsal Hata Tanılama (`src/explorer/diagnostics.py`)**: Windows Gezgini sürükle-bırak, dosya seçici, Copy-as-path tırnakları, PowerShell `&` ön eki, Türkçe/Unicode yollar ve uzun yollar tek ortak çözümleyicide birleştirildi; UNC, eşlenmiş ağ sürücüsü, reparse-point/OneDrive, dosya kilidi (sharing violation), erişim engeli ve şifreli/bozuk dosya durumları açık düzeltme adımlarıyla ayrıştırıldı.
- **Kademeli & Yetenek-Farkında Okuma (`src/explorer/reader.py`, `discovery.py`, `worker.py`)**: Güvenli `defusedxml` ZIP/OOXML doğrulamasından sonra kademeli Stage 1 envanter, sanal `QTableView` + `QAbstractTableModel` sayfalı önizleme (`ooxml_stream`, `python-calamine`, `openpyxl` yedek), arka plan `QThread` yürütmesi ve iptal desteği eklendi; ağır V2 toplu iş / kontrat / konsolidasyon / ML akışları varsayılan arayüzden kaldırıldı.
- **Yalın Çevrimdışı Dağıtım (`ExcelLens-v3.0.0-Windows.zip`, `requirements-explorer.txt`, `THIRD_PARTY_NOTICES.txt`)**: Varsayılan dağıtım paketi yalnızca 6 çekirdek Explorer wheel'ini (`defusedxml`, `openpyxl`, `et_xmlfile`, `PySide6-Essentials`, `shiboken6`, `python-calamine`) içerecek şekilde sadeleştirildi; önceki `v2.0.0` ve `v1.0.0` sürümleri korundu.

## 2.0.0 (Stable — Nihai V2 Sürümü)

- **Stable Sürüm Yükseltmesi (`src/version.py`, `pyproject.toml`, `tools/build_pilot.py`, `.github/workflows/release.yml`)**: `2.0.0-rc1` üzerinde doğrulanan tüm Workbook Intelligence, Relational Schema Advisor, Batch & Partner Intelligence, Bronze/Silver/Gold mutabakatı, 7 bölümlü Light/Dark masaüstü arayüzü (`src/gui.py`, `src/v2/gui_theme.py`) ve 8/8 zorunlu performans kapısı **2.0.0 Stable** olarak yayımlandı.
- **Windows Yerel Ayar & Uzaktan CI Düzeltmesi (`main.py`, `tests/test_r01_duckdb_polars.py`)**: `configure_stdio()` çağrısı doğrudan `main.main()` giriş noktasına eklenerek `cp1252` gibi UTF-8 olmayan Windows konsol kodlamalarında Türkçe CLI çıktılarında oluşan `UnicodeEncodeError` giderildi; uzaktan `windows-latest` CI koşumunda **166/166 test** doğrulandı.
- **Kanoni̇k Dağıtım & Ürün Sitesi (`ExcelLens-v2.0.0-Windows.zip`, `docs/index.html`, `docs/RELEASE_NOTES_v2.0.0.md`)**: Hash sabitlenmiş varsayılan 8 çevrimdışı wheel (`requirements-experimental.txt` kurulum dışında) ile resmi `ExcelLens-v2.0.0-Windows.zip` paketi ve `.sha256` yan dosyası oluşturuldu; `dist/ExcelLens-1.0.0-Stable-Windows.zip` (`sha256=37203be0...`) ve `v1.0.0` sürümü bozulmadan korundu.

## 2.0.0-rc1 (V2 Release Candidate — Nihai Ürün, Priority Zero, Masaüstü UX ve Salt-Python Performans Kapanışı)

- **Merkezi Sürüm ve Taşınabilir Çıktılar (`src/version.py`, `main.py`)**: Ürün, motor (`2.0.0-rc1`), rapor/plan şema sürümleri ve build kimliği (`v2.0.0-rc1-offline-win64`) tek modülde toplandı; CLI `--version` bayrağı ve temsilî çıktı klasörlerinde sıfır geliştirici mutlak yolu garantisi sağlandı.
- **Priority Zero Bütünlük Çözümleri (`src/v2/partner_contracts.py`, `batch_store.py`, `consolidator.py`, `batch.py`, `batch_reporter.py`, `drift.py`, `model_builder.py`, `schema_advisor.py`)**: İmzalı/hash’li eşleştirme onay anlık görüntüleri (`canonical_content_sha256`), çift/revize teslimlerde zorunlu açık kullanıcı kararı (`disposition_required`), `EXCEPT ALL` ve `_gold_lineage` ile Bronze→Silver→Gold mutabakatı, `BIGINT`/`DECIMAL(p,s)`/`DATE`/`TIMESTAMP`/`BOOLEAN`/`VARCHAR` fiziksel DuckDB tip projeksiyonu ve katalog mutabakatı, tutarlı `run_id` ve semantik vs ham başlık sapması ayrımı eklendi. AS-IS (`flowchart LR`) ve TO-BE (`erDiagram`) Mermaid diyagramları ayrıştırıldı.
- **Güvenlik ve Performans Kapanışı (`src/analyzer.py`, `src/v2/ingest.py`)**: `scan_worksheet_single_pass` öncesinde arka `<sheetProtection>` öge kontrolü zorunlu tutuldu (`_xml_bytes_clearly_unrestricted`); `expat.DefaultHandler`/`DefaultHandlerExpand` temizlenerek (`DefusedXMLParser` DTD/entity kancaları tam korunarak) izole taze alt-süreçlerde `100 MiB structure` medyan `27.556s <= 30s` ve `500 MiB structure` `138.011s <= 240s` ile **8/8 zorunlu performans hedefi** salt Python’da kapatıldı.
- **Birleşik 7 Bölümlü Masaüstü Uygulaması (`src/v2/gui_theme.py`, `src/gui.py`)**: Light/Dark tema, TR/EN, Hızlı İnceleme / Gelişmiş Analiz akışı, Home, Workbook, Batch & Partners, Data Models, Quality & Compare, Exports & History, Settings & Diagnostics bölümleri, geçici dosya kilidi olmadan tembel içe aktarım (`0.582s` soğuk açılış medyanı) ve Windows oturumunda 9 ekran görüntülü görsel doğrulama tamamlandı.
- **Paketleme (`ExcelLens-2.0.0-rc1-Windows.zip`)**: `requirements-experimental.txt` (`fastexcel`) varsayılan kurulumdan çıkarıldı; `dist/ExcelLens-1.0.0-Stable-Windows.zip` korunarak RC1 paketi ve temiz kurulum (boşluk + Türkçe yol) doğrulandı.

## 1.0.0 (Stable — Masaüstü Arayüz, Rehber Motoru ve Nihai Sürüm)

- **Modern Çevrimdışı Masaüstü Arayüz (`src/gui.py`, `ExcelLens.cmd`, `Run.cmd`)**: Terminal bağımlılığını ortadan kaldıran yüksek DPI uyumlu yerel arayüz eklendi. Kapatılıp açılabilen animasyonlu 4 adımlı rehber, açık dosya salt-okunur ve hedef klasör yazma izin onay butonları, moda göre dinamikleşen izin paneli, bölge seçici, model planı onaylayıcı ve canlı ilerleme çubuğu sunar.
- **Akıllı Hata Çözümleme ve Önceliklendirilmiş Öneriler (`src/guidance.py`, `src/reporter.py`)**: `incomplete_export`, `shared_strings_restricted`, `formula_export_permission`, `local_required` ve `plan_approval` dahil tüm engeller için değer sızdırmayan Türkçe/İngilizce açıklamalar ve arayüzde tek tıkla uygulanabilen çözüm butonları eklendi; HTML Yönetici Özeti paneline *Önerilen Eylemler ve Yol Haritası* eklendi.
- **Nihai Paket ve Sürüm Hizalama**: Dağıtım paketi `ExcelLens-1.0.0-Stable-Windows.zip` olarak güncellendi; `docs/index.html` kapsamlı dokümantasyonla yenilendi.

## 2.0.0-RC1 (Sertleştirme Güncellemesi)

- **XML Akış İyileştirmesi (`src/security.py`, `src/extractor.py`)**: `DefusedXMLParser` güvenlik geri çağrıları (DTD/entity/harici referans engeli) korunarak doğrudan expat ön denetim ve kayıt akışı eklendi; `cell()` içinde stil/tip çözümlemesi tek geçişe indirildi.
- **CLI Kullanılabilirlik ve Sıfır-Sızıntı Tanılama (`main.py`, `src/security.py`, `src/exporter.py`)**: Etkileşimli terminal menüsüne PowerShell sürükle-bırak yol temizliği (`& '...'` / tek tırnak / kaçışlı tırnak) eklendi; `incomplete_export` ve kısmi sonuçlarda değer/dosya adı sızdırmadan yalnızca sabit neden kodları ve takma adlar (`[shared_strings_restricted, S001/T002:hidden_intersection]`) raporlandı.
- **Granüler `--allow-visible-shared-strings` Kapsamı (`main.py`, `src/models.py`, `src/extractor.py`, `src/analyzer.py`, `src/reporter.py`)**: Varsayılan fail-closed davranış korunarak, yalnızca açık yetkiyle `profile`/`architecture`/`export` modlarında gizli sayfa/satır/sütunlara dokunmadan yalnızca görünür korumasız hücrelerin indekslediği `sharedStrings` girişlerinin okunması sağlandı (`shared_strings_scoped_visible_only`).
- **Dahili Saf-Python MS-CFB / MS-OVBA Statik VBA Okuyucu (`src/vba_reader.py`, `src/analyzer.py`, `check_environment.py`)**: `oletools`/`win-unicode-console` wheel engeli kaldırılarak gerçek `.xlsm` ikili `vbaProject.bin` dosyalarının (`VBA/dir` TLV + MS-OVBA RLE) harici bağımlılık olmadan statik denetimi eklendi; korumalı (`DPB=`/`CMG=`/`GC=`) ve bozuk/bomba akışlar fail-closed reddedilir.
- **Doğrulama**: Sentetik ikili MS-CFB/RLE VBA ve sertleştirme testleri eklendi; test paketi **102/102 PASS** (`0` hata, `0` atlama).

## 2.0.0-RC1

- **FR01 Düzeltmeleri**: 1900/1904 tarih seri sınırları (negatif seriler, 1900 `[0,1)` sahte gün ayrımı, yuvarlanmış mikrosaniye), çok bölümlü sayı biçimi (`positive;negative;zero;text`) ayrıştırması, 64 basamaklı Welford hassasiyeti ve boş kuantil koruması, `-0.0` entropi normalleştirmesi, tam sayı anahtar/FK kontrolleri, tek tırnaklı sayfa adı çözümü (`unquote_sheet`), paylaşılan formül çift sayım düzeltmesi ve graf kenar tekilleştirme.
- **FR03/FR04 Analitik SQL ve Dönüşüm Sertleştirmesi**: `--analytical-sql` opt-in çıktısı (`analytics/analytical.sqlite`, `schema.sql`, `analytical_mapping.json`, `example_queries.sql`), `exact_integer` / `scaled_integer_with_text` / `exact_decimal_text` / `iso_date_text` / `boolean_integer` / `text` tip politikaları, tam canonical-analitik ön yayım mutabakatı ve `decompose()` değer düzeyinde FD koruması.
- **FR05/FR10 Kapsam ve Terminoloji**: Altı kovada çakışmasız hücre muhasebesi, eksik konumların ayrı bildirimi, `Net_Earned_Premium` / `Net_Written_Premium` / `Gross_Earned_Premium` / `Paid_Claims` / `Incurred_Claims` kavramları, para birimi bağlamı, KPI gruplama, yapısal bulgu sıralaması ve eksiksiz TR/EN yerelleştirme.
- **FR06/FR09 Güvenlik ve Raporlama**: `savepassword` bağlantı niteliği sansürü, Yönetici Özeti ilk ekranı, erişilebilir `<figure>`/`<figcaption>` SVG mimari/bağımlılık diyagramları, yazdırma ve odak halkaları.
- **FR02 Performans ve Ölçüm**: `XmlRecords` ve ASCII `coord()` sıcak yol iyileştirmeleri; 10 MB tüm modlar, 100 MB `metadata`/`structure`/`profile`/`architecture` ve 500 MB `metadata` ölçümleri (500 MB `structure`/`profile`/`architecture`/`export` 600 sn bütçesi nedeniyle `NOT VALIDATED AT 500 MB`).
- **Doğrulama**: 72 temel + 25 yeni inceleme testi = **97 test geçti**.

## 2.0.0

- V1 CLI giriş noktaları ve testleri korunarak architecture ve ayrı izinli export eklendi. V1 dağıtım ZIP’i özgün hash’iyle arşivde duruyor.
- Sabit güvenlik bütçeleriyle standard ve large profiller, paylaşılan metinler için kümeli SQLite yazımı ve sınırlı okuma önbelleği, seyrek XML callback iyileştirmeleri.
- Excel Table öncelikli çok bölgeli keşif, basit birleşik başlık ve tekrar/toplam ayırımları, scoped adlar ve desteklenen yapılandırılmış tablo referansları.
- Yerel Türkçe, İngilizce ve sınırlı Fransızca sözlük; KPI kapsamı ve lineage; exact, sampled ve partial ilişkisel gözlemler; AS-IS/TO-BE ve ERD.
- Canonical SQLite, keşif planı, açık onaylı rename/reorder/append/decompose, tam typed satır ve join/tekrar mutabakatı, kaynak ve çıktı hash raporu.
- Internal ad politikası, HTML bölüm navigasyonu ve SVG, XLSX sütun özeti, düşük çeşitlilikte değer ifşasını azaltan bastırma. SQLGlot ile gerçek sentetik SQL ayrıştırma doğrulaması.

Dokümante edilen sınırlar arasında sınırlı Excel formül grameri, başlık keşfinde sezgisel sınırlar, örneklem ve karşılaştırma bütçeleri, test edilmemiş gerçek VBA ve Python 3.15 ile 500 MB kapsamı bulunur.

## 1.0.0

- Windows terminal akışı, çevrimdışı ortam kontrolü, üç gizlilik kapsamı ve SHA-256 bütünlük kapısı.
- Bütçeli ZIP/XML, ilişkilerle bağlı bileşen envanteri, seyrek satır okuyucu ve profil için onaylı SQLite taşması.
- Statik A1 taraması, sayfa ve sınırlı hücre grafı, formül ve terim tabanlı KPI adayları.
- Eşikli veri kalitesi özeti, Welford, tip 7 IQR ve MAD.
- Ortak sonuç modelinden bağımsız HTML ve openpyxl ile XLSX rapor şablonları, sentetik üretici ve pilot paket.

Bilinen sınırlar arasında tanınmayan formül grameri, aralıkların hücre grafına açılmaması, koruma belirsizliğinde VBA envanteri, sınırlı SQL lehçesi ve Power Query/Power Pivot ikili içeriklerinin envanteri bulunur. Python ve bağımlılıkların test kapsamı [doğrulama kaydında](docs/VERIFICATION.md) yer alır.
