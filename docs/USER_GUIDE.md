# Kullanım ve kurum pilotu

> **v3.1.0 Kurulum ve Dağıtım Rehberi (TR / EN):** Üç dağıtım paketi (**Windows Çevrimdışı Paketi `ExcelLens-v3.1.0-Windows.zip`**, **Yalnızca TXT Kaynak Paketi `ExcelLens-v3.1.0-Source-TXT.zip`** ve **Çevrimdışı Bağımlılık Wheelhouse `ExcelLens-v3.1.0-Wheelhouse-Windows-x64.zip`**) için kopyala-yapıştır PowerShell adımları [INSTALL_TR.txt](../INSTALL_TR.txt), [INSTALL_EN.txt](../INSTALL_EN.txt) ve [INSTALL.md](INSTALL.md) belgelerinde yer alır.

## Hızlı Kurulum Betiği (PowerShell — IT Onaylı Çevrimdışı Kurulum)

Kurumunuzun onayladığı yerel çalışma klasörüne **`ExcelLens-v3.1.0-Windows.zip`** paketini indirdikten/aktardıktan sonra aşağıdaki standart adımlarla birkaç saniyede kurulum yapıp masaüstü arayüzünü başlatabilirsiniz:

~~~powershell
# 1. ZIP SHA-256 doğrulaması ve onaylı yerel klasöre açma
$Zip = '.\ExcelLens-v3.1.0-Windows.zip'
(Get-FileHash $Zip -Algorithm SHA256).Hash
Get-Content "$Zip.sha256"
Expand-Archive $Zip -DestinationPath .\ExcelLens-App
Set-Location .\ExcelLens-App

# 2. Temiz sanal ortam (.venv) oluşturma ve 6 sabitlenmiş çevrimdışı wheel kurulumu
py -3.13 -m venv .venv
$Py = (Resolve-Path '.\.venv\Scripts\python.exe').Path
$Wh = (Resolve-Path '.\wheelhouse').Path
& $Py -m pip --disable-pip-version-check install --no-index --only-binary=:all: --require-hashes --find-links "$Wh" `
  -r requirements.txt -r requirements-optional.txt -r requirements-explorer.txt

# 3. Ortam doğrulama ve masaüstü arayüzünü başlatma
& $Py -m pip check
& $Py main.py --version
.\ExcelLens.cmd
~~~

> **Yalnızca TXT Kaynak Paketi (`ExcelLens-v3.1.0-Source-TXT.zip`):** Kurumsal kaynak kod incelemesi gerekiyorsa `ExcelLens-v3.1.0-Source-TXT.zip` paketini kullanın. Bu paket klasör yapısını koruyan 72 ayrı `.txt` kaynak dosyası ile `MANIFEST.json.txt`, `INSTALL_EN.txt` ve `INSTALL_TR.txt` içerir (ikili wheel/DLL/çalıştırılabilir dosya içermez). Kurulum için `ExcelLens-v3.1.0-Wheelhouse-Windows-x64.zip` veya onaylı bir iç paket deposu kullanın. Ayrıntılı adımlar için bkz. [INSTALL_TR.txt](../INSTALL_TR.txt) ve [INSTALL.md](INSTALL.md).

> **Kurum Politikası Notu:** Bu yazılımın telif, lisanslama ve kod imzalama hakları kişisel olarak yazara aittir (`LICENSE`). Kurulum yönetici yetkisi veya uç nokta koruma değişikliği gerektirmez. Şirket bilgisayarlarında indirme kısıtları varsa paketleri doğrudan kurumsal IT onaylı iç depo, artifact sunucusu veya yetkili iç transfer kanalı üzerinden alın; kurumsal güvenlik/indirme filtrelerini aşmak için dosya uzantısı değiştirme gibi yöntemler kullanmayın.

## Rapor oluşturma

1. Kaynak dosyayı ve kurumca onaylanmış mevcut, doğrudan yerel çıktı klasörünü belirleyin. Mümkünse kaynak kitap Excel’de kapalı olsun.
2. PowerShell’de **Run.cmd** dosyasını başlatın. Kaynak dosya yolunu, izinli analiz seviyesini, çıktı dizinini ve biçimi girin. Seviye boş bırakılırsa **metadata**, biçim boş bırakılırsa **html** seçilir.
3. Terminalde gösterilen rapor klasörü adını verdiğiniz çıktı klasöründe bulun. HTML dosyasını kurumun onayladığı bir tarayıcıda, XLSX dosyasını Excel’de açabilirsiniz.

| Seviye | İçerik |
|---|---|
| metadata | Paket bileşenleri, görünürlük toplamları, boyut ve durum |
| structure | Görünür korumasız sayfalar, tablo alanı, formül sayıları, statik bağımlılıklar, saptanan makro ve bağlantılar |
| profile | Yapı sonuçları ve izinli bölge değerleri üzerinden toplu veri kalitesi |
| architecture | Bölge, kavram, ilişki ve öneriler. İsteğe bağlı kaynak-bağlı plan |
| export | Açık izinle canonical SQLite ve doğrulama. Onaylı plan varsa ayrı model |

**Özet** bölümünde kapsam, süre ve kaynak bütünlüğü bulunur. **Yapı** bölümünde S001/T001/C001 gibi takma adlar listelenir. **Bağımlılıklar** kenar yönünü kaynak → bağımlı gösterir. **Bulgular** ve **KPI Adayları** ekip incelemesine girdi sağlar. **Denetim Sınırları** kısmi sonucun nedenlerini ve uygulanan bütçeleri açıklar.

| Kod | Sonuç ve eylem |
|---|---|
| 0 | İstenen kapsam ve biçim tamamlandı. |
| 2 | Dosya biçimini, CLI seçeneklerini ve mevcut yerel çıktı klasörünü kontrol edin. Bozuk ve şifreli dosyalar reddedilir. |
| 3 | Kısmi sonuç. Rapor oluştuysa Denetim Sınırları bölümüne bakın. Yalnız XLSX istendiğinde ve openpyxl eksik olduğunda rapor oluşmaz. |
| 4 | Güvenlik veya bütünlük engeli. Kaynağı ve uygulanan sınırı kurum içinde inceleyin. |
| 5 | Okuma, yazma veya beklenmeyen çalışma hatası. Erişim ve boş alanı kontrol edin. |
| 130 | Ctrl+C veya etkileşimli giriş kesildi. |

**--allow-temp-data** seçeneğini ancak profile, architecture veya export sırasında ortak metinlerin onaylı çıktı dizininde geçici olarak tutulmasına izin verilmişse kullanın. Bellek bütçesi aşılırsa ortak metinler sınırlı SQLite indeksine yazılabilir. Normal kapanışta dosya kaldırılır. Güç kesintisinden sonra kurumun saklama politikasına göre .strings-* ve .excel-lens-* klasörlerini kontrol edin.

## Ad görünürlüğü ve veri ihracı

- **redacted** takma adları, güvenli özetleri ve bastırma kurallarını kullanır. **internal** sadece onaylanan görünür sayfa, tablo ve başlık adlarını gösterir. CLI için **--report-policy internal --allow-internal-names**, etkileşimli menü için **INTERNAL** onayı gerekir.
- **--allow-visible-shared-strings**: Çalışma kitabında gizli sayfa/satır/sütun varken varsayılan davranış gizlilik gereği `sharedStrings.xml` havuzunu kapatır (`shared_strings_restricted`). Yalnızca yetkili modlarda (`profile`, `architecture`, `export`) **--allow-visible-shared-strings** verildiğinde gizli/korumalı sayfa ve satır/sütunlara dokunulmadan yalnızca görünür korumasız hücrelerin referans verdiği ortak metin indeksleri kapsama alınır (`shared_strings_scoped_visible_only`); gizli sütun/satırlarla kesişen bölgeler yine fail-closed reddedilir.
- **architecture --emit-plan** salt yerel bir model planı ve rapor üretir. Plan kaynak SHA-256 değerine bağlıdır. Gerekirse **--terminology** ile rollerin bilinen JSON anahtarlarına en çok 80 yerel terim ekleyin.
- **export --allow-data-export** veya etkileşimli **EXPORT** onayı ham içerik ve özgün başlık içeren SQLite (`extracted/tables.sqlite`) ve eşleştirme belgelerini izinli dizine yazar. **--analytical-sql** ayrıca sıradan isimli sütunlar, kanıtlanmış ölçekli tam sayı / kesin metin tipleri ve örnek sorgular içeren `analytics/analytical.sqlite`, `schema.sql`, `analytical_mapping.json` ve `example_queries.sql` dosyalarını üretir ve canonical katmanla birebir doğrular. **--region S001/T001** gibi seçimi tekrarlayabilirsiniz. Çakışan ve çözülemeyen bölgeleri rapordan inceleyin. Formüllü veri için ayrıca **--allow-formula-data** gerekir. Saklanan formül/önbellek metni pasiftir.
- Öneriyi iş tanımı ve grain açısından doğruladıktan sonra planın bir kopyasında üst düzey **approved** alanını ve uygulanacak farklı bölgelere ait işlemlerin **approved** alanlarını true yapın. Diğer operasyonlar false kalabilir. **--plan** ile aynı kaynağı ve ad politikasını kullanın. Uyuşmayan veya çakışan plan reddedilir.
- **documentation/validation.json** seçili canonical satırların ve varsa modelin durumunu gösterir. Raporun genel kapsamı kısmi olabilir. **manifest.json** çıktı dosyalarının SHA-256 değerlerini taşır. SQLite ve eşleştirme belgeleri ham içerik politikasına tabidir.

Başlangıçta **standard** profili kullanılır. Büyük kaynak için IT’nin dinamik bellek ve boş alan koşullarını doğrulayıp **--resource-profile large** seçin. Limit aşımlarını Denetim Sınırları bölümünden değerlendirin.

## Sentetik pilot

1. Kurum IT onayını, aktarım kanalını, onaylı wheel dizinini ve doğrudan yerel giriş/çıkış dizinlerini doğrulayın.
2. ZIP paketini onaylı kanaldan taşıyın. **Get-FileHash -Algorithm SHA256** sonucunu yayımlanan değerle karşılaştırın, sonra içeriği açın.
3. Paketi açtığınız dizinde ortamı kontrol edin. **safe_xml** ve istenen biçime göre **xlsx** alanlarını kontrol edin.
4. Sentetik çalışma kitabı üretin. Üç modu önce HTML ile, XLSX kullanılabiliyorsa her iki biçimle çalıştırın. Örnek kasıtlı olarak INDIRECT, yapılandırılmış referans, dış referans ve hücre döngüsü içerir. Structure/profile için kısmi rapor beklenir.
5. Sonuçları kurum içinde değerlendirin. Yetki kapsamındaki gerçek kitapla önce metadata ve structure çalıştırın. Profile aşaması için ayrıca hücre içeriği işleme yetkisini doğrulayın.
6. Kurum içi geri bildirimde kapsam, limit ve açıklamaları kaydedin. Kitapları, raporları, çıktıları ve yolları kurumun onayladığı ortamda tutun.
7. V2 sentetik örneği için üreticiye **--architecture-fixture --name 'Sentetik Mimari.xlsx'** verin. Önce architecture ve planı, sonra izinli export ile validation.json ve manifesti kontrol edin. Gerçek export ayrı veri sahibi ve IT onayı gerektirir.

~~~powershell
$Pilot = 'C:\Approved\ExcelLens\Pilot'
$Reports = Join-Path $Pilot 'Reports'
New-Item -ItemType Directory -Force -Path @($Pilot, $Reports) | Out-Null
.\Run.cmd --check --output "$Reports"
python examples\generate_samples.py --output "$Pilot"
$Source = Join-Path $Pilot 'Sentetik Bütçe.xlsx'
foreach ($Mode in @('metadata', 'structure', 'profile')) {
    .\Run.cmd "$Source" --mode $Mode --format html --output "$Reports"
    "Exit code $LASTEXITCODE"
}
~~~
