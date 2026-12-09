# ExcelLens v2.0.0 (Stable)

> **Release Status:** **v2.0.0 Stable** — Official offline release (`https://github.com/furkzel/excellens/releases/tag/v2.0.0`). Canonical Windows archive: `ExcelLens-v2.0.0-Windows.zip` (+ `.sha256` sidecar). Historical `dist/ExcelLens-1.0.0-Stable-Windows.zip` (`sha256=37203be00d783339a72b1b3dcb76534f5cff57bfc3941272cca05925f377f4cb`) and GitHub release `v1.0.0` remain preserved untouched.

- **Web Sayfası ve Dokümantasyon**: https://furkzel.github.io/excellens/
- **Sürümler (GitHub Releases)**: https://github.com/furkzel/excellens/releases/tag/v2.0.0
- **Doğrudan İndirme (v2.0.0 ZIP & SHA-256)**: https://github.com/furkzel/excellens/releases/download/v2.0.0/ExcelLens-v2.0.0-Windows.zip · https://github.com/furkzel/excellens/releases/download/v2.0.0/ExcelLens-v2.0.0-Windows.zip.sha256
- **Kaynak Depo**: https://github.com/furkzel/excellens
- **Lisans ve Haklar**: [Tüm Hakları Saklıdır (Personal / All Rights Reserved)](LICENSE)

ExcelLens v2.0.0, finansal planlama, aktüerya, sigortacılık ve veri mühendisliği ekipleri için **tamamen çevrimdışı, salt okunur** masaüstü Workbook Intelligence ve Batch Data Engineering uygulamasıdır. Yalnızca **.xlsx** ve **.xlsm** dosyalarını statik olarak denetler; makro/formül/Power Query **çalıştırmaz**; şifreli dosyalar, eski `.xls` ve ikili `.xlsb` kapsam dışındadır.

## Temel Yetenekler ve Güvenlik Sınırları

- **Birleşik 7 Bölümlü Masaüstü Uygulaması (`src/gui.py`, `ExcelLens.cmd`)**: Açık/Koyu tema (`Light`/`Dark`), TR/EN dil seçimi, *Hızlı İnceleme (Quick Inspection)* ve *Gelişmiş Analiz (Advanced Analysis)* seviyeleriyle Home, Workbook, Batch & Partners, Data Models, Quality & Compare, Exports & History ve Settings & Diagnostics bölümlerini sunar. Hiçbir arayüz işlemi örtük veri veya formül ihracı izni açmaz.
- **Analiz Modları**:
  - **metadata**: paket girişleri, sayfa görünürlüğü ve nesne envanteri (sayfa içeriği açmaz).
  - **structure**: görünür/korumasız sayfa yapısı, formüller, aralık-duyarlı bağımlılık grafı, statik SQL ve saf Python MS-CFB/MS-OVBA RLE VBA envanteri (`src/vba_reader.py`).
  - **profile**: Polars/Welford destekli veri kalitesi ve gizlilik eşikleri.
  - **architecture**: iki aşamalı tam-nüfus DuckDB PK/FK/FD doğrulaması, 15 rol sınıflandırması, bağımsız AS-IS (`flowchart LR`) / TO-BE (`erDiagram`) Mermaid & SVG diyagramları ve onaylanabilir `transformation_plan_v2.json`.
  - **export**: kayıpsız canonical SQLite (`extracted/tables.sqlite`), isteğe bağlı analitik SQL (`--analytical-sql`) ve tipli, katalog mutabakatlı DuckDB / SQLite veritabanı (`--export-duckdb`, `--model-sqlite`).
- **Batch & Partner Intelligence (`src/v2/batch.py`, `consolidator.py`)**: Çoklu iş ortağı klasör/manifest işleme, onaylı iş ortağı kontratları, TR/EN açıklamalı sütun eşleştirme, şema vs dağılım sapması, dayanıklı SQLite checkpoint/resume ve açık tekil-karar kapılı Bronze/Silver/Gold mutabakatı (`EXCEPT ALL` ve 64-basamak `Decimal`).
- **Kapsam ve Ortam Sınırları**:
  - **Doğrulanan Çalışma Zamanı Matrisi**: Windows x64 + CPython **3.13** (`3.13-win_amd64`, bundle `pyarrow==26.0.1` ABI sebebiyle).
  - **Desteklenen Biçimler & Statik Sınır**: Yalnızca statik `.xlsx` ve `.xlsm`; şifreli dosyalar, `.xls` ve `.xlsb` desteklenmez; VBA, Power Query ve Excel formülleri çalıştırılmaz.
  - **Önbellek vs Hesaplama & Örneklem**: Excel formülleri yeniden hesaplanmaz (yalnızca pasif formül metni ve önbellek durumu bildirilir); örneklem sonuçları tam nüfus doğrulaması yerine geçmez.
  - **500 MiB Ölçek Sınırı**: 500 MiB üzerinde yalnızca `metadata` (`1.04s`) ve `structure` (`138.01s`, 37.2 MiB Peak WS) doğrulanmıştır; tam profilleme/ihraç 500 MiB’de doğrulanmamıştır.
  - **Deneysel Okuyucular & Kurumsal Onay**: `fastexcel` varsayılan kurulum dışındadır; kurumsal dağıtım ilgili kurumun IT ve bilgi güvenliği onayına tabidir.

---

## Çevrimdışı Kurulum ve Çalıştırma (Windows x64 · Python 3.13)

1. **ZIP SHA-256 doğrulaması ve açma** (Türkçe karakter ve boşluk içeren yerel yollar desteklenir):

```powershell
$PackageDir = 'C:\Approved\ExcelLens'
Set-Location $PackageDir
Get-FileHash .\ExcelLens-v2.0.0-Windows.zip -Algorithm SHA256
Get-Content .\ExcelLens-v2.0.0-Windows.zip.sha256
Expand-Archive .\ExcelLens-v2.0.0-Windows.zip -DestinationPath .\App
Set-Location .\App
```

2. **Temiz venv oluşturma ve varsayılan 8 çevrimdışı wheel’i hash zorunlu kurma** (`requirements-experimental.txt` varsayılan kuruluma dahil edilmez):

```powershell
python -m venv .venv
$Python = (Resolve-Path '.\.venv\Scripts\python.exe').Path
$Wheels = (Resolve-Path '.\wheelhouse').Path
& $Python -m pip --disable-pip-version-check install --no-index --only-binary=:all: --require-hashes --find-links "$Wheels" `
  -r requirements.txt -r requirements-optional.txt -r requirements-sql.txt -r requirements-v2.txt -r requirements-arrow.txt
& $Python -m pip check
& $Python main.py --version
```

3. **Masaüstü arayüzünü veya CLI’ı başlatın**:
   - Masaüstü GUI: `ExcelLens.cmd` (veya argümansız `.\Run.cmd`).
   - CLI yardım / ortam kontrolü: `.\Run.cmd --check --output C:\Approved\Reports`.
   - Çıkış kodları: `0` tam başarı, `2` geçersiz argüman/biçim/eksik izin, `3` kısmi sonuç (*Denetim Sınırları* içinde belgelenir), `4` güvenlik/bütünlük/mutabakat engeli, `5` G/Ç hatası, `130` kullanıcı iptali.

---

## Belgeler ve İnceleme Kayıtları

- [Kullanım ve kurum pilotu](docs/USER_GUIDE.md)
- [V2 Mimari Belirtimi](V2_ARCHITECTURE.md) · [Yol Haritası](V2_ROADMAP.md)
- [Metodoloji](docs/METHODOLOGY.md) · [Bağımlılıklar ve lisanslar](docs/DEPENDENCIES.md)
- [Doğrulama kaydı](docs/VERIFICATION.md) · [R04 Kabul Özeti](V2_RELEASE_ACCEPTANCE.md)
- [Bakım ve paketleme](docs/MAINTENANCE.md)
