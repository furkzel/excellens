# ExcelLens V2.0 (RC1)

- **Web İndirme Sayfası**: https://furkzel.github.io/excellens/
- **İndirilebilir Sürümler (GitHub Releases)**: https://github.com/furkzel/excellens/releases
- **Kaynak Depo**: https://github.com/furkzel/excellens
- **Lisans ve Haklar**: [Tüm Hakları Saklıdır (Personal / All Rights Reserved)](LICENSE)

ExcelLens, finansal planlama ve veri mimarisi ekipleri için çevrimdışı yerel çalışma kitabı denetim aracıdır. Yalnızca **.xlsx** ve **.xlsm** dosyalarını salt okunur kabul eder. Şifreli dosyalar, eski `.xls` ve ikili `.xlsb` kapsam dışındadır.

- **metadata**: paket ve sayfa envanteri.
- **structure**: görünür/korumasız sayfa yapısı, formüller, statik bağımlılıklar, saptanan makro ve bağlantılar.
- **profile**: eşikli veri kalitesi ve sayısal istatistikler.
- **architecture**: çok bölgeli keşif, kapsam muhasebesi, kavram/ilişki analizi, SVG mimari diyagramları ve isteğe bağlı onay planı.
- **export**: açık izinle canonical SQLite (`extracted/tables.sqlite`) ve ayrı **--analytical-sql** seçeneğiyle sorgulanabilir analitik SQLite (`analytics/analytical.sqlite`). Gizli sayfa/satır/sütun içeren dosyalarda yalnızca görünür korumasız hücrelerin ortak metinlerini kapsamak için isteğe bağlı **--allow-visible-shared-strings** bayrağı kullanılabilir.
- **Dahili statik VBA denetimi**: Harici `oletools` gerektirmeden saf Python MS-CFB / MS-OVBA RLE okuyucu (`src/vba_reader.py`) ile korumasız `.xlsm` `vbaProject.bin` modüllerini salt okunur denetler; parola korumalı projeleri fail-closed reddeder.

---

## Hızlı Başlangıç (Türkçe — Kurumsal Çevrimdışı Kurulum ve Pilot)

1. **Onaylı yerel dizini seçin ve ZIP SHA-256 doğrulamasını yapın** (kurumun güvendiği digest ile karşılaştırın):

```powershell
$PackageDir = 'C:\Approved\ExcelLens'
Set-Location $PackageDir
Get-FileHash .\ExcelLens-V2.0.0-RC1-Workplace-Pilot.zip -Algorithm SHA256
Get-Content .\ExcelLens-V2.0.0-RC1-Workplace-Pilot.zip.sha256
Expand-Archive .\ExcelLens-V2.0.0-RC1-Workplace-Pilot.zip -DestinationPath .\App
Set-Location .\App
```

2. **Temiz venv oluşturun ve yalnızca paket içi wheel’lerle hash zorunlu çevrimdışı kurun**:

```powershell
python -m venv .venv
$Python = (Resolve-Path '.\.venv\Scripts\python.exe').Path
$Wheels = (Resolve-Path '.\wheelhouse').Path
& $Python -m pip --disable-pip-version-check install --no-index --only-binary=:all: --require-hashes --find-links "$Wheels" -r requirements.txt
# XLSX raporu gerekiyorsa:
& $Python -m pip --disable-pip-version-check install --no-index --only-binary=:all: --require-hashes --find-links "$Wheels" -r requirements-optional.txt
# Statik SQL sorgu analizi onaylıysa:
& $Python -m pip --disable-pip-version-check install --no-index --only-binary=:all: --require-hashes --find-links "$Wheels" -r requirements-sql.txt
```

3. **Ortam denetimi (`--check`) ve onaylı çıktı dizinlerini önceden oluşturma**:

```powershell
$DataDir = 'C:\Approved\ExcelLens\Data'
$Reports = 'C:\Approved\ExcelLens\Reports'
New-Item -ItemType Directory -Force -Path @($DataDir, $Reports) | Out-Null
.\Run.cmd --check --output "$Reports"
```

4. **Sentetik örnek üretimi, `architecture` ve extract-only (+ `--analytical-sql`) çalıştırma**:

```powershell
& $Python examples\generate_samples.py --output "$DataDir" --name 'Sentetik Mimari.xlsx' --architecture-fixture
$Source = Join-Path $DataDir 'Sentetik Mimari.xlsx'
.\Run.cmd "$Source" --mode architecture --emit-plan --format both --output "$Reports"
"Exit=$LASTEXITCODE"
.\Run.cmd "$Source" --mode export --allow-data-export --analytical-sql --format both --output "$Reports"
"Exit=$LASTEXITCODE"
```

5. **Onaylı plan ile model üretimi** (gerçek veri planını asla otomatik onaylamayın; önce ekiple inceleyin):

```powershell
$PlanSrc = (Get-ChildItem "$Reports\ExcelLens-*\model_plan.json" | Select-Object -First 1).FullName
$PlanObj = Get-Content $PlanSrc -Raw | ConvertFrom-Json
$PlanObj.approved = $true
($PlanObj.operations | Where-Object { $_.op -eq 'decompose' } | Select-Object -First 1).approved = $true
$ApprovedPlan = Join-Path $DataDir 'approved_plan.json'
$PlanObj | ConvertTo-Json -Depth 10 | Set-Content $ApprovedPlan -Encoding UTF8
.\Run.cmd "$Source" --mode export --allow-data-export --analytical-sql --plan "$ApprovedPlan" --output "$Reports"
```

6. **Rapor açma, dönüş kodları ve doğrulama**:
   - Çıktı klasörü: `$Reports\ExcelLens-<hex>\` (`Invoke-Item "$Reports\ExcelLens-...\report.html"`).
   - Dönüş kodları: `0` tam başarılı, `2` geçersiz argüman/biçim/onay, `3` kısmi sonuç (ayrıntılar *Denetim Sınırları* içinde), `4` güvenlik/bütünlük/mutabakat reddi, `5` G/Ç veya beklenmeyen hata, `130` kullanıcı kesmesi.
   - Doğrulama: `documentation\validation.json` ve `manifest.json` dosyalarını inceleyin (`status: "verified"`).
   - Güvenli temizlik: Deneme tamamlandığında yalnızca sentetik `$DataDir` ve `$Reports` altındaki test klasörlerini kurum politikasına uygun biçimde silin; `.strings-*` / `.excel-lens-*` artık klasör kalmadığını kontrol edin.

---

## Belgeler ve Kayıtlar

- [Kullanım ve kurum pilotu](docs/USER_GUIDE.md)
- [Metodoloji](docs/METHODOLOGY.md)
- [Bağımlılıklar ve lisanslar](docs/DEPENDENCIES.md)
- [Doğrulama kaydı](docs/VERIFICATION.md)
- [Final bağımsız inceleme raporu](docs/FINAL_REVIEW_REPORT.md)
- [Bakım ve paketleme](docs/MAINTENANCE.md)
