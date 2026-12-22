# ExcelLens 4.1.0

Adds the Reconstruction Blueprint. Includes all shared-folder fixes of 4.0.4. The native engine, its two wheels and every dependency pin are unchanged.

## English

- **Reconstruction Blueprint** on the Overview page and in the Extract Data dialog saves one ZIP that describes how a workbook is built, so that a synthetic version can be rebuilt.
- The package covers cell states and layout, formula patterns with their ranges and exceptions, dependencies, tables, validation ranges, charts and pivots, and key relationships with expected match counts.
- Original values, names, headers, paths, macro code, query code and connection details are left out. Keys become random group identifiers that stay equal across the included workbooks. A final check stops the export if it finds source text.
- Up to eight related workbooks can be added. A link counts as confirmed only if its stored path matches the selected file. Linked workbooks that were not added are described as stubs.
- Everything runs offline and on demand. Existing files are never replaced, and Cancel leaves no partial package.

**Acceptance status:** installation, the export and the native engine were exercised on CPython 3.13. The native engine on CPython 3.15 has not been verified at run time. Speed and memory use on a real corporate share, and reconstruction of a real corporate workbook, are pending owner validation.

**Limits:** privacy filtering cannot guarantee anonymity. Row heights, filters, conditional formatting rules, macro code, Power Query code and data model measures are not described. Hidden and protected sheets are not read. The package lists its own gaps in `validation/coverage.json`.

## Türkçe

- Genel Bakış sayfasındaki ve Veri Çıkar penceresindeki **Yeniden Üretim Paketi**, bir çalışma kitabının nasıl kurulduğunu anlatan tek bir ZIP kaydeder. Böylece sentetik bir sürümü yeniden kurulabilir.
- Paket; hücre durumlarını ve yerleşimi, aralıkları ve istisnalarıyla formül kalıplarını, bağımlılıkları, tabloları, doğrulama aralıklarını, grafikleri, pivotları ve beklenen eşleşme sayılarıyla anahtar ilişkilerini kapsar.
- Özgün değerler, adlar, başlıklar, yollar, makro kodu, sorgu kodu ve bağlantı bilgileri pakete alınmaz. Anahtarlar, eklenen kitaplar arasında eşitliğini koruyan rastgele grup kimliklerine dönüşür. Son denetim kaynak metin bulursa dışa aktarmayı durdurur.
- En fazla sekiz ilişkili çalışma kitabı eklenebilir. Bir bağlantı yalnızca kayıtlı yolu seçilen dosyayla eşleşirse doğrulanmış sayılır. Eklenmeyen bağlantılı kitaplar taslak olarak tanımlanır.
- Tüm işlem çevrimdışı ve yalnızca istendiğinde çalışır. Mevcut dosyaların üzerine yazılmaz, iptal edildiğinde yarım paket kalmaz.

**Kabul durumu:** kurulum, dışa aktarma ve yerel motor CPython 3.13 ile çalıştırıldı. CPython 3.15 üzerindeki yerel motor çalışma sırasında doğrulanmadı. Gerçek bir kurumsal paylaşımdaki hız ve bellek kullanımı ile gerçek bir kurumsal kitabın yeniden oluşturulması, ürün sahibinin doğrulamasını bekliyor.

**Sınırlar:** gizlilik süzgeci anonimliği garanti edemez. Satır yükseklikleri, filtreler, koşullu biçimlendirme kuralları, makro kodu, Power Query kodu ve veri modeli ölçüleri tanımlanmaz. Gizli ve korumalı sayfalar okunmaz. Paket kendi eksiklerini `validation/coverage.json` dosyasında listeler.

# ExcelLens 4.0.4

Not released separately. These changes are part of 4.1.0. The native engine, its two wheels and every dependency pin are unchanged.

## English

- Opening a workbook from a shared folder reads the file fewer times: one sequential pass that also calculates SHA-256, and one fresh check of the live file before the workspaces open. Version 4.0.3 made three full passes and many small reads.
- The first pass keeps the compressed file in memory only when the RAM budget has ample room. The buffer is dropped when other work needs the memory, and always before the workspaces open. Otherwise ExcelLens reads the share in cached 256 KiB blocks. It never copies the workbook to disk.
- The loading screen shows the current step and the MiB read, and says when the shared folder has stopped answering.
- A new workbook waits, for a limited time, until the previous one has returned its memory. The automatic RAM budget no longer shrinks because of memory that ExcelLens itself already uses.
- Memory errors now list the failed operation, the budget, and used and free memory. A connection lost during the scan is reported as a network problem.

**Acceptance status:** tested on a simulated share. Speed and acceptance on a real corporate share are pending owner validation. Opening from a share still depends on network and server speed.

## Türkçe

- Paylaşılan klasörden açılan kitap daha az kez okunur: SHA-256 değerini de hesaplayan bir sıralı okuma ve çalışma alanları açılmadan önce canlı dosyanın bir kez yeniden doğrulanması. 4.0.3 sürümü üç tam okuma ve çok sayıda küçük okuma yapıyordu.
- İlk okuma, sıkıştırılmış dosyayı yalnızca RAM bütçesinde yeterince yer varsa bellekte tutar. Başka bir iş belleğe gereksinim duyduğunda ve her durumda çalışma alanları açılmadan önce bu alan boşaltılır. Yer yoksa paylaşım, önbelleğe alınan 256 KiB bloklar hâlinde okunur. Kitap hiçbir zaman diske kopyalanmaz.
- Yükleme ekranı geçerli adımı ve okunan MiB miktarını gösterir, paylaşılan klasör yanıt vermediğinde bunu belirtir.
- Yeni kitap, önceki kitabın belleğini geri vermesini sınırlı bir süre bekler. Otomatik RAM bütçesi, ExcelLens'in zaten kullandığı bellek yüzünden artık küçülmez.
- Bellek hataları başarısız işlemi, bütçeyi, kullanılan ve boş belleği listeler. Tarama sırasında kopan bağlantı ağ sorunu olarak bildirilir.

**Kabul durumu:** simüle edilmiş bir paylaşımda test edildi. Gerçek bir kurumsal paylaşımdaki hız ve kabul, ürün sahibinin doğrulamasını bekliyor. Paylaşımdan açma süresi hâlâ ağ ve sunucu hızına bağlıdır.

# ExcelLens 4.0.3

Compatibility maintenance for Windows shared folders. The native engine, its two wheels and every dependency pin are unchanged. This release makes no new engine or performance claim.

## English

- Open .xlsx and .xlsm workbooks from authorized Windows file shares (SMB), by mapped drive letter or UNC path, in the desktop application and the single-workbook command line. Access uses the current Windows session and permissions. The source is always read-only.
- Save new exports to a shared folder. ExcelLens builds the complete output in local temporary storage, then publishes it under a new name. It never replaces an existing file on a share.
- Locked, denied, missing, disconnected and changed workbooks are reported separately in English and Turkish.
- Settings, caches, temporary databases and scratch files stay on local storage.
- The application wheel now includes the full Rust library notices. The published excellens-native 4.0.2 wheels still omit that file.

**Acceptance status:** tested on a simulated share. Mapped-drive and UNC acceptance on a real corporate share is pending owner validation. The native engine was exercised on CPython 3.13 only in this release.

Not supported: WebDAV, SharePoint and OneDrive locations, links and cloud placeholders, replacing files on a share, and network paths in batch jobs or the legacy Tkinter interface. A Windows call that is waiting for a lost share cannot be interrupted. The window stays responsive, and cancellation completes when Windows returns.

## Türkçe

- .xlsx ve .xlsm çalışma kitapları, yetkili Windows dosya paylaşımlarından (SMB) eşlenmiş sürücü harfi veya UNC yolu ile masaüstü uygulamasında ve tek kitaplık komut satırında açılabilir. Erişim, geçerli Windows oturumunu ve izinlerini kullanır. Kaynak her zaman salt okunurdur.
- Yeni dışa aktarmalar paylaşılan klasöre kaydedilebilir. ExcelLens çıktının tamamını yerel geçici alanda oluşturur, ardından yeni bir adla yayımlar. Paylaşımdaki mevcut bir dosyayı asla değiştirmez.
- Kilitli, erişimi reddedilen, bulunamayan, bağlantısı kopan ve değişen kitaplar Türkçe ve İngilizce olarak ayrı ayrı bildirilir.
- Ayarlar, önbellekler, geçici veritabanları ve ara dosyalar yerel depolamada kalır.
- Uygulama wheel paketi artık Rust kitaplık bildirimlerinin tamamını içerir. Yayımlanmış excellens-native 4.0.2 paketlerinde bu dosya hâlâ eksiktir.

**Kabul durumu:** simüle edilmiş bir paylaşımda test edildi. Gerçek bir kurumsal paylaşımda eşlenmiş sürücü ve UNC kabulü, ürün sahibinin doğrulamasını bekliyor. Bu sürümde yerel motor yalnızca CPython 3.13 ile çalıştırıldı.

Desteklenmeyenler: WebDAV, SharePoint ve OneDrive konumları, bağlantılar ve bulut yer tutucuları, paylaşımdaki dosyaların değiştirilmesi, toplu işlerde veya eski Tkinter arayüzünde ağ yolları. Kopan bir paylaşımı bekleyen Windows çağrısı yarıda kesilemez. Pencere yanıt vermeyi sürdürür ve iptal, Windows döndüğünde tamamlanır.

# ExcelLens 4.0.2

The application and matching Windows x64 native wheels are now available through PyPI. See [installation](docs/installation.md) for connected and offline use. The compiled engine builds are unchanged from the 4.0.1 distribution.

# Historical releases
# ExcelLens 4.0.1 · Native Edition (Python Compatibility Release)

## English

ExcelLens 4.0.1 adds full standard Windows x64 CPython 3.15 compatibility while preserving standard CPython 3.13 compatibility:

- **CPython 3.15 Native Wheel**: Built `excellens_native-4.0.1-cp315-cp315-win_amd64.whl` (`build_id: 01ab2ff5d10321c5`, PyO3 0.30.1, Visual Studio Community 2022) from the approved Rust source, preserving algorithms, security boundaries, and pyexpat 2.11.0 integration.
- **Preserved CPython 3.13 Native Wheel**: Retained the verified `excellens_native-4.0.0.dev4-cp313-cp313-win_amd64.whl` (`build_id: 40516af3b888a726`) untouched.
- **Dependencies**: Added verified `cp315-cp315-win_amd64` wheels for `pyarrow==26.0.1` and `python-calamine==0.10.0`; all other pinned dependencies (including `PySide6-Essentials==6.12.1`, `shiboken6==6.12.1`, `duckdb==2.0.1`, `polars==2.2.0`, `fastexcel==0.22.0`, `openpyxl==3.1.5`, `defusedxml==0.7.1`, `sqlglot==27.0.0`) remain at the exact same versions.
- **Universal Installer & Text-Only Preparation Kit**: `Install.ps1` auto-detects standard Windows x64 CPython 3.15 or 3.13 (preferring 3.15 when both are present, with `-Python` override and `-PreparationKit` single-command connected install) and rejects unsupported versions, 32-bit interpreters, and free-threaded builds. `ExcelLens-v4.0.1-Preparation-Kit-Text.zip` contains exclusively genuine UTF-8 text files with single `.txt` extensions and generates interpreter-specific or universal verified offline wheelhouses.

**Release Scope & Prior Acceptance:** Historical v4.0.0 offscreen acceptance remained HOLD (W07/W08 hit `cell_budget`; W03 took 35.81 s partial; W09 took 164.32 s offscreen / 45 s separate manual observation under unmatched conditions). No universal time or exhaustive analysis guarantee applies. Install side by side with previous versions in a fresh local folder.

## Türkçe

ExcelLens 4.0.1, standart CPython 3.13 uyumluluğunu koruyarak standart Windows x64 CPython 3.15 uyumluluğu ekler:

- **CPython 3.15 Yerel Wheel**: Onaylı Rust kaynağından `excellens_native-4.0.1-cp315-cp315-win_amd64.whl` (`build_id: 01ab2ff5d10321c5`, PyO3 0.30.1, Visual Studio Community 2022) derlendi; algoritmalar, güvenlik sınırları ve pyexpat 2.11.0 bütünleştirmesi korundu.
- **Korunan CPython 3.13 Yerel Wheel**: Doğrulanmış `excellens_native-4.0.0.dev4-cp313-cp313-win_amd64.whl` (`build_id: 40516af3b888a726`) değiştirilmeden korundu.
- **Bağımlılıklar**: `pyarrow==26.0.1` ve `python-calamine==0.10.0` için doğrulanmış `cp315-cp315-win_amd64` wheel paketleri eklendi; diğer tüm sabitlenmiş bağımlılıklar aynı sürümlerde korundu.
- **Evrensel Kurucu ve Yalnızca Metin Hazırlık Paketi**: `Install.ps1` standart Windows x64 CPython 3.15 veya 3.13 yorumlayıcılarını otomatik algılar (ikisi de varsa 3.15'i tercih eder; `-Python` ve bağlantılı tek komutlu `-PreparationKit` desteği sunar) ve desteklenmeyen, 32 bit veya free-threaded kurulumları reddeder. `ExcelLens-v4.0.1-Preparation-Kit-Text.zip` yalnızca tek `.txt` uzantılı gerçek UTF-8 metin dosyaları içerir.

**Sürüm Kapsamı:** Önceki v4.0.0 ekran dışı kabul kararı HOLD olarak kaydedilmiştir (W07/W08 `cell_budget` sınırına takıldı; W03 35,81 sn kısmi; W09 ekran dışı 164,32 sn / ayrı elle gözlem 45 sn). Önceki sürümleri koruyup yeni sürümü temiz bir klasöre kurun.

---

# ExcelLens 4.0.0 · Native Edition

The frozen Dev5 desktop integrated the prebuilt 4.0.0.dev4 Rust engine with the Python and Qt application on Windows x64 CPython 3.13.

