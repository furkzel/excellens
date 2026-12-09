# v1.0.0 (Stable) bağımsız inceleme ve yerel doğrulama

**Durum**: `V1_0_0_STABLE_READY` (Windows 11 x64 + Python 3.13.17 üzerinde masaüstü GUI, CLI ve çevrimdışı kurulum doğrulandı; Python 3.15, 500 MB tam tarama modları ve kurumsal kabul sınırları aşağıda açıkça belirtilmiştir)  
**Tarih**: 8 Aralık 2026

## Sürüm, bütünlük ve ortam

- Özgün **ExcelLens-V1.0.0-Workplace-Pilot.zip** (347.500 bayt, `02/12/2026 15:20:29`) ve **ExcelLens-V2.0.0-Workplace-Pilot.zip** (874.416 bayt, `02/12/2026 16:16:26`) ile `.sha256` yan dosyaları `dist/` altında değiştirilmeden korundu. Bu oturumda OS ACL okuma engeli (`PermissionError: Access is denied`) nedeniyle V1/V2 ZIP ve `.sha256` dosyalarının içerik SHA-256 doğrulaması **BLOCKED** olarak kaydedilmiştir; ACL veya işletim sistemi güvenlik ayarları değiştirilmemiştir.
- Çalışma dizini Git deposu değildir.
- Doğrulanan çalışma zamanı: Windows 11 Pro 10.0.26200 (64-bit), Intel Core i5-12500H, Python **3.13.17 x64**. Kilitlenen wheel sürümleri: **defusedxml 0.7.1**, **openpyxl 3.1.5**, **et_xmlfile 2.0.0**, isteğe bağlı **sqlglot 27.0.0**.
- **Python 3.15**: Bu makinede Python 3.15 yorumlayıcısı yüklü değildir (**NOT VALIDATED ON PYTHON 3.15**). Yalnızca Python 3.13.17 x64 ve Astral CPython 3.12.12 yorumlayıcıları mevcuttur.

## Test ve bağımsız oracle özeti

- Başlangıç baz çizgisi: **72/72 test** (41 V1 + 31 V2) geçti.
- Final geliştirme ve temiz kurulum (`v1.0.0` Stable) test sonucu: **107/107 test** (`0` başarısız, `0` atlandı).
  - `test_fr01_math_oracles.py`: 1900/1904 tarih sınırları (`-1`, `0`, `0.5`, `1`, `59`, `60`, `61`, taşma, yuvarlanmış mikrosaniye), çok bölümlü sayı biçimleri (`#,##0.00;(#,##0.00);"-";@`), 64 basamak Welford (`10^22 + [1..20]`), `Fraction` tip-7 kuantil/MAD/IQR, `-0.0` olmayan entropi, Tarjan SCC ve uzunluk oracle’ları, tek tırnaklı sayfa adları, paylaşılan formül çift sayım önlemesi ve dönüş kodları (`0, 2, 3, 4`).
  - `test_fr03_analytical_sql.py`: `--analytical-sql` izin kapısı, Orders/Products `JOIN`/`GROUP BY`/`SUM`, 1–6 ölçekli `scaled_integer_with_text`, yüksek hassasiyetli `exact_decimal_text`, `000012` öncü sıfırlar, `""` vs `NULL`, SQL enjeksiyon başlıklı çift tırnak koruması, redacted HTML/XLSX sızıntı kontrolü ve ön yayım hata geri alması.
  - `test_fr04_transformations.py`: `decompose` satır/çokluk ve değer düzeyinde stil-bağımsız FD doğrulaması, analitik görünümlerle birebir mutabakat, sahte/onaysız/çift/bölge-dışı plan reddi.
  - `test_fr05_coverage_lineage.py`: `Sentetik Mimari.xlsx` (6 sayfa, 8 bölge, 136 gövde satırı, 467 taranan fiziksel hücre) için alt kova toplamlarının tam eşitliği (`26 + 432 + 2 + 0 + 7 + 0 = 467`), 16 eksik konumun ayrı raporlanması, `Net_Earned_Premium` ve para birimi ayrımı, yapısal öneri sıralaması.
  - `test_fr06_security_privacy.py`: XXE/DTD/entity, bozuk XML, ZIP oranı/boyut bombası, XLSX literal formül enjeksiyonu (`=`, `+`, `-`, `@`, `\t`, `\r` için `<f>` yok), HTML CSP (`default-src 'none'`) ve dış URL yokluğu, `docProps`/bağlantı/makro sızıntı kontrolü, ağ/alt-süreç engeli.
  - `test_fr08_vba_sql.py`: SQLGlot CTE + çoklu JOIN + DDL/DML/çoklu komut reddi, Power Query / Data Model envanteri, VBA statik tokenizasyonu ve dahili saf Python MS-CFB / MS-OVBA RLE okuyucu (`src/vba_reader.py`) üzerinde gerçek ikili `vbaProject.bin` modül ayrıştırması, `DPB=` koruma reddi ve bozuk/bomba RLE engellemesi.
  - `test_fr10_terminology_reporting.py`: HTML ve XLSX kanonik satır/durum eşitliği, 3 erişilebilir `<figure>`/`<figcaption>` SVG diyagramı, TR/EN terminoloji tamlığı.
  - `test_v21_hardening.py`: Doğrudan expat XML güvenlik/eşlik testleri, PowerShell etkileşimli yol temizliği, sıfır sızıntılı CLI tanı kodları ve `--allow-visible-shared-strings` izolasyon testleri (gizli sütun/satır/sayfa sızıntı sıfır kontrolü ve taşmalı SQLite indeksi dahil).
  - `test_gui_and_guidance.py`: `src/guidance.py` tek tıkla hata çözümü ve önceliklendirilmiş öneri kuralları, HTML Yönetici Özeti öneri paneli, `src/gui.py` dosya/klasör/plan izin kapıları ve gerçek Tkinter masaüstü arayüzü (animasyonlu rehber aç/kapat, mod/dil geçişi, aksiyon butonları) duman testi.
- Tarayıcı görsel kontrolü: Sandbox ortamında headless Chrome ve Edge ekran görüntüsü yazamadığından görsel onay **PENDING** durumundadır; yapısal HTML/SVG/XLSX mutabakatı tam doğrulanmıştır.

## Ölçek ve performans özeti (FR02)

Donanım: Windows 11 Pro, i5-12500H, 23,73 GB RAM. Bütçeler: mod başına en fazla 600 sn duvar saati, en fazla 12 GB geçici disk, hedef peak working set < 1 GB. Tüm geçici büyük dosyalar ölçüm sonrası temizlenmiştir (`PERFORMANCE.json` `v2-rc1-review`).

| Sıkıştırılmış / Açılmış bayt | Mod | Satır / Hücre | Duvar (s) | Peak WS (bayt) | Durum / Not |
|---:|---|---:|---:|---:|---|
| 10.627.423 / 46.111.605 | metadata | — | 0,040 | 33.763.328 | PASS (2 sayfa, V2.1 sertleştirme) |
| 10.627.423 / 46.111.605 | structure | 30.723 / 983.046 | 35,864 | 34.693.120 | PASS (V2.1 sertleştirme) |
| 10.627.423 / 46.111.605 | profile | 30.723 / 983.046 | 32,458 | 36.040.704 | PASS (`distinct/duplicate_budget`) |
| 10.627.423 / 46.111.605 | architecture | 30.723 / 983.046 | 57,754 | 39.337.984 | PASS (`distinct/duplicate_budget`) |
| 10.627.423 / 46.111.605 | export | 30.723 / 983.046 | 168,659 | 44.306.432 | PASS (çıktı 126,2 MB) |
| 104.912.623 / 463.908.756 | metadata | — | 0,223 | 33.927.168 | PASS (2 sayfa, V2.1 sertleştirme) |
| 104.912.623 / 463.908.756 | structure | 302.595 / 9.682.950 | 134,649 | 34.717.696 | PASS (RC1 374,19s → 134,65s) |
| 104.912.623 / 463.908.756 | profile | 302.595 / 9.682.950 | 578,995 | 36.249.600 | PASS (`distinct/duplicate_budget`, RC1 ölçümü) |
| 104.912.623 / 463.908.756 | architecture | 302.595 / 9.682.950 | 573,625 | 39.739.392 | PASS (`distinct/duplicate_budget`, RC1 ölçümü) |
| 104.912.623 / 463.908.756 | export | — | — | — | NOT RUN (tahmini ~1.580 s > 600 s bütçe) |
| 500.074.225 / 2.213.982.268 | metadata | — | 1,163 | 33.525.760 | PASS (5 sayfa, 1.442.159 gövde satırı) |
| 500.074.225 / 2.213.982.268 | structure | ≥ 1.500.000 (kısmi) | 600,05 (kesildi) | — | **NOT VALIDATED AT 500 MB** (600 s bütçe aşımı) |
| 500.074.225 / 2.213.982.268 | profile / architecture / export | — | — | — | **NOT VALIDATED AT 500 MB** |

## Kurum kabulü

Kurumsal IT incelemesi, Python 3.15 uyumluluğu, gerçek veri pilotu, tarayıcı görsel onayı ve iş sahibi kabulü ayrı kapılardır ve bu yerel doğrulamayla tamamlanmış sayılmaz.

---

## V2 (`2.0.0-rc1`) R04 Doğrulama Özeti

- **Kapsam & Sürüm**: `2.0.0-rc1` Release Candidate (`V2_RELEASE_ACCEPTANCE.md`). `dist/ExcelLens-1.0.0-Stable-Windows.zip` (`sha256=37203be00d783339a72b1b3dcb76534f5cff57bfc3941272cca05925f377f4cb`) değiştirilmeden korunur.
- **Test Paketi**: Tüm R00–R04 regresyon ve adversarial testleri (`166` birim test, `0` hata, `0` atlama) Windows 11 x64 + Python 3.13.17 x64 üzerinde doğrulanmıştır.
- **İzole Performans Kapıları (8/8 PASS — `R04_BENCHMARK.json`)**:
  - `10 MiB`: `structure` `2.840s <= 8s`, `profile` medyan `6.235s <= 12s`, `export` `9.961s <= 45s` (`+DuckDB`: `13.261s`).
  - `100 MiB`: `structure` 3 izole koşum (`27.556s`, `27.705s`, `27.442s`, medyan **`27.556s <= 30s`**), `profile` 3 izole koşum (`56.940s`, `57.484s`, `57.516s`, medyan **`57.484s <= 60s`**), `architecture` `76.524s <= 90s`, `export` `94.475s <= 120s`.
  - `500 MiB`: `metadata` `1.043s`, `structure` **`138.011s <= 240s`** (`37.2 MB` Peak WS, `0 B` geçici disk). `500 MiB` üzerinde `profile`/`architecture`/`export` **NOT VALIDATED AT 500 MB** olarak kapsam dışıdır.
- **Grafiksel Masaüstü UX ve Temiz Kurulum**: Windows grafik oturumunda `9` ekran görüntüsü (`artifacts/r04_gui_screenshots/`) ile Light/Dark tema, `960x680` boyutlandırma, soğuk başlatma medyan `0.582s` ve tepki gecikmeleri (`< 40 ms` UI geçişi) doğrulanmış; boşluk ve Türkçe karakter içeren yolda varsayılan `8` wheel ile temiz çevrimdışı kurulum tamamlanmıştır.

---

## V2 (`2.0.0 Stable`) Yayın Yükseltmesi

- `2.0.0-rc1` sürüm adayı (`R04_RELEASE_CANDIDATE_VERIFIED`, `166/166` test, `8/8` zorunlu performans hedefi) `2.0.0` Stable sürüme yükseltilmiş, kanonik paket adı `ExcelLens-v2.0.0-Windows.zip` olarak belirlenmiştir ([RELEASE_NOTES_v2.0.0.md](RELEASE_NOTES_v2.0.0.md), [V2_RELEASE_ACCEPTANCE.md](../V2_RELEASE_ACCEPTANCE.md)). `dist/ExcelLens-1.0.0-Stable-Windows.zip` (`sha256=37203be00d783339a72b1b3dcb76534f5cff57bfc3941272cca05925f377f4cb`) değiştirilmeden korunur.
