# ExcelLens v3.1.0 — Installation & Deployment Guide (EN / TR)

[English](#english) · [Türkçe](#turkce) · [INSTALL_EN.txt](../INSTALL_EN.txt) · [INSTALL_TR.txt](../INSTALL_TR.txt) · [Product Site](https://furkzel.github.io/excellens/)

---

<a id="english"></a>

## English

### 1. Distribution Artifacts (v3.1.0)

| Artifact | Purpose | Size | SHA-256 |
|---|---|---|---|
| [`ExcelLens-v3.1.0-Windows.zip`](https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Windows.zip) ([`.sha256`](https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Windows.zip.sha256)) | **Windows Offline Package** — self-contained archive with source, `ExcelLens.cmd`, and 6 pinned wheels | 83.9 MB | `38cc2608611ad2f798b0393e6777b1f22810b3d9d15ec98ce93ae0136211d5ed` |
| [`ExcelLens-v3.1.0-Source-TXT.zip`](https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Source-TXT.zip) ([`.sha256`](https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Source-TXT.zip.sha256)) | **TXT-Only Source Package** — 72 separate `.txt` source/config files preserving directory tree + `MANIFEST.json.txt`, `INSTALL_EN.txt`, `INSTALL_TR.txt` (zero binaries) | 390.9 KB | `87759ce55ddf00ec0446f75ec037949267a4108d33931a0436dac8baf87011a7` |
| [`ExcelLens-v3.1.0-Wheelhouse-Windows-x64.zip`](https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Wheelhouse-Windows-x64.zip) ([`.sha256`](https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Wheelhouse-Windows-x64.zip.sha256)) | **Offline Dependency Wheelhouse** — 6 pinned Windows x64 / Python 3.13 `.whl` packages, `manifest.json`, `SHA256SUMS.txt`, and license notices | 83.4 MB | `43e31f3b6b1917f0bac70df3081d0301f19bb8f4616a09f9a39b9e442f9fc3b2` |

#### Which Artifacts Are Required?

- **Standard Offline Installation (ZIP permitted):** Download `ExcelLens-v3.1.0-Windows.zip` only.
- **Institutional Source Review + Offline Deployment:** Download `ExcelLens-v3.1.0-Source-TXT.zip` + `ExcelLens-v3.1.0-Wheelhouse-Windows-x64.zip`.
- **Institutional Source Review + Approved Internal Package Index (or Pre-Installed Python 3.13 Env):** Download `ExcelLens-v3.1.0-Source-TXT.zip` only (no wheelhouse download needed).

---

### 2. Prerequisites

- **OS & Python:** Windows x64 (`win_amd64`) with approved Python **3.13** (`py -3.13` or `python` on `PATH`).
- **Folder:** A direct local folder with write access (e.g. `C:\Approved\ExcelLens`). Avoid UNC network shares or cloud-synced reparse folders.
- **No Privileges / Policy Changes Required:** Runs cleanly without administrator rights, without internet access (offline wheelhouse), and without modifying PowerShell execution policies or endpoint protection.

---

### 3. TXT-Only Source ZIP Installation (PowerShell)

See [INSTALL_EN.txt](../INSTALL_EN.txt) for the standalone plain-text guide bundled inside `ExcelLens-v3.1.0-Source-TXT.zip`.

```powershell
# 1. Verify SHA-256 and extract into a review directory
$WorkDir   = 'C:\Approved\ExcelLens'
$ReviewDir = Join-Path $WorkDir 'Review'
Set-Location $WorkDir
(Get-FileHash .\ExcelLens-v3.1.0-Source-TXT.zip -Algorithm SHA256).Hash
Get-Content .\ExcelLens-v3.1.0-Source-TXT.zip.sha256
Expand-Archive .\ExcelLens-v3.1.0-Source-TXT.zip -DestinationPath $ReviewDir

# 2. Review the source manifest
$Manifest = Get-Content (Join-Path $ReviewDir 'MANIFEST.json.txt') -Raw | ConvertFrom-Json
$Manifest | Select-Object product, product_version, release_tag, source_commit, supported_runtime
$Manifest.required_runtime_dependencies | Format-Table package, version, wheel_filename, license -AutoSize
$Manifest.files | Format-Table distributed_path, original_path, size_bytes -AutoSize

# 3. Provision approved source files into a new local directory (rejects traversal/overwrite)
$AppDir = Join-Path $WorkDir 'App'
if ($AppDir -match '^(\\\\|//)' -or (Test-Path -LiteralPath $AppDir)) {
  throw "Destination must be a new local directory: $AppDir"
}
New-Item -ItemType Directory -Path $AppDir | Out-Null
$ReviewRoot = (Resolve-Path -LiteralPath $ReviewDir).Path.TrimEnd('\') + '\'
$AppRoot    = (Resolve-Path -LiteralPath $AppDir).Path.TrimEnd('\') + '\'
foreach ($f in $Manifest.files) {
  if ($f.original_path -match '(^|[\\/])\.\.([\\/]|$)|^[\\/]|:' -or
      $f.distributed_path -match '(^|[\\/])\.\.([\\/]|$)|^[\\/]|:') {
    throw "Unsafe path in manifest: $($f.original_path)"
  }
  $src = [System.IO.Path]::GetFullPath((Join-Path $ReviewRoot $f.distributed_path))
  $dst = [System.IO.Path]::GetFullPath((Join-Path $AppRoot $f.original_path))
  if (-not $src.StartsWith($ReviewRoot, [System.StringComparison]::OrdinalIgnoreCase) -or
      -not $dst.StartsWith($AppRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Path traversal rejected: $($f.original_path)"
  }
  if (Test-Path -LiteralPath $dst) { throw "Refusing to overwrite: $dst" }
  if ((Get-FileHash -LiteralPath $src -Algorithm SHA256).Hash.ToLower() -ne $f.sha256) {
    throw "SHA-256 mismatch: $($f.distributed_path)"
  }
  New-Item -ItemType Directory -Force -Path (Split-Path $dst -Parent) | Out-Null
  Copy-Item -LiteralPath $src -Destination $dst
}

# 4. Create or select an approved Python 3.13 x64 virtual environment
Set-Location $AppDir
py -3.13 -m venv .venv
$Python = (Resolve-Path '.\.venv\Scripts\python.exe').Path

# 5A. Install the 6 pinned dependencies from Offline Dependency Wheelhouse:
$DepsDir = Join-Path $WorkDir 'Deps'
(Get-FileHash (Join-Path $WorkDir 'ExcelLens-v3.1.0-Wheelhouse-Windows-x64.zip') -Algorithm SHA256).Hash
Expand-Archive (Join-Path $WorkDir 'ExcelLens-v3.1.0-Wheelhouse-Windows-x64.zip') -DestinationPath $DepsDir
$Wheels = (Resolve-Path (Join-Path $DepsDir 'wheelhouse')).Path
& $Python -m pip --disable-pip-version-check install --no-index --only-binary=:all: --require-hashes --find-links "$Wheels" `
  -r requirements.txt -r requirements-optional.txt -r requirements-explorer.txt

# 5B. Or from an approved institutional package index (skip 5A):
# & $Python -m pip --disable-pip-version-check install --index-url "<ApprovedInternalIndexUrl>" --only-binary=:all: --require-hashes `
#   -r requirements.txt -r requirements-optional.txt -r requirements-explorer.txt

# 6. Verify and launch ExcelLens
& $Python -m pip check
& $Python main.py --version
& $Python main.py --check
.\ExcelLens.cmd
```

---

### 4. Pinned Runtime Dependencies

`ExcelLens-v3.1.0-Source-TXT.zip` contains **no native/binary dependencies**. Those 6 pinned packages are provided by `ExcelLens-v3.1.0-Windows.zip`, `ExcelLens-v3.1.0-Wheelhouse-Windows-x64.zip`, or your organization's package repository:

| Package | Version | Wheel Filename | SHA-256 | License |
|---|---|---|---|---|
| `defusedxml` | `0.7.1` | `defusedxml-0.7.1-py2.py3-none-any.whl` | `a352e7e428770286cc899e2542b6cdaedb2b4953ff269a210103ec58f6198a61` | PSFL |
| `PySide6-Essentials` | `6.12.1` | `pyside6_essentials-6.12.1-cp310-abi3-win_amd64.whl` | `b5b31abbf2d5c64e8b756d81b198744ef62b0a3c47f0e33ca87523fdd369a9ea` | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only |
| `shiboken6` | `6.12.1` | `shiboken6-6.12.1-cp310-abi3-win_amd64.whl` | `2f1946526681a6b18c5cb9bc3dd40c30d1eb1e074d5ae092ab05ecdd9b50b8ff` | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only |
| `python-calamine` | `0.10.0` | `python_calamine-0.10.0-cp313-cp313-win_amd64.whl` | `dae9518a2201dd1e28c6e50fa599407c29bf39948c28bad25febf09b70460fde` | MIT |
| `openpyxl` | `3.1.5` | `openpyxl-3.1.5-py2.py3-none-any.whl` | `5282c12b107bffeef825f4617dc029afaf41d0ea60823bbb665ef3079dc79de2` | MIT |
| `et_xmlfile` | `2.0.0` | `et_xmlfile-2.0.0-py3-none-any.whl` | `7a91720bc756843502c3b7504c77b8fe44217c85c537d85037f0f536151b2caa` | MIT |

---

<a id="turkce"></a>

## Türkçe

### 1. Dağıtım Paketleri (v3.1.0)

| Paket | Amaç | Boyut | SHA-256 |
|---|---|---|---|
| [`ExcelLens-v3.1.0-Windows.zip`](https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Windows.zip) ([`.sha256`](https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Windows.zip.sha256)) | **Windows Çevrimdışı Paketi** — kaynak kod, `ExcelLens.cmd` ve 6 sabitlenmiş wheel paketini birlikte içerir | 83.9 MB | `38cc2608611ad2f798b0393e6777b1f22810b3d9d15ec98ce93ae0136211d5ed` |
| [`ExcelLens-v3.1.0-Source-TXT.zip`](https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Source-TXT.zip) ([`.sha256`](https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Source-TXT.zip.sha256)) | **Yalnızca TXT Kaynak Paketi** — klasör hiyerarşisini koruyan 72 ayrı `.txt` kaynak/ayar dosyası + `MANIFEST.json.txt`, `INSTALL_EN.txt`, `INSTALL_TR.txt` (ikili dosya yok) | 390.9 KB | `87759ce55ddf00ec0446f75ec037949267a4108d33931a0436dac8baf87011a7` |
| [`ExcelLens-v3.1.0-Wheelhouse-Windows-x64.zip`](https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Wheelhouse-Windows-x64.zip) ([`.sha256`](https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Wheelhouse-Windows-x64.zip.sha256)) | **Çevrimdışı Bağımlılık Wheelhouse** — 6 sabitlenmiş Windows x64 / Python 3.13 `.whl` paketi, `manifest.json`, `SHA256SUMS.txt` ve lisans bildirimleri | 83.4 MB | `43e31f3b6b1917f0bac70df3081d0301f19bb8f4616a09f9a39b9e442f9fc3b2` |

#### Hangi Senaryo İçin Hangi Paketler Gerekir?

- **Standart Çevrimdışı Kurulum (ZIP izni varsa):** Yalnızca `ExcelLens-v3.1.0-Windows.zip` indirin.
- **Kurumsal Kaynak İncelemesi + Çevrimdışı Kurulum:** `ExcelLens-v3.1.0-Source-TXT.zip` + `ExcelLens-v3.1.0-Wheelhouse-Windows-x64.zip` indirin.
- **Kurumsal Kaynak İncelemesi + Onaylı İç Paket Deposu (veya Hazır Python 3.13 Ortamı):** Yalnızca `ExcelLens-v3.1.0-Source-TXT.zip` indirin (wheelhouse indirmeniz gerekmez).

---

### 2. Yalnızca TXT Kaynak ZIP Kurulum Adımları (PowerShell)

Bağımsız düz metin rehberi için ZIP içindeki [INSTALL_TR.txt](../INSTALL_TR.txt) dosyasına bakın. Yönetici yetkisi, internet bağlantısı (çevrimdışı wheelhouse ile), PowerShell yürütme ilkesi değişikliği veya uç nokta güvenlik ayarı değişikliği gerekmez.

```powershell
# 1. SHA-256 doğrulaması ve inceleme klasörüne çıkarma
$WorkDir   = 'C:\Approved\ExcelLens'
$ReviewDir = Join-Path $WorkDir 'Review'
Set-Location $WorkDir
(Get-FileHash .\ExcelLens-v3.1.0-Source-TXT.zip -Algorithm SHA256).Hash
Get-Content .\ExcelLens-v3.1.0-Source-TXT.zip.sha256
Expand-Archive .\ExcelLens-v3.1.0-Source-TXT.zip -DestinationPath $ReviewDir

# 2. Kaynak bildirimini inceleme
$Manifest = Get-Content (Join-Path $ReviewDir 'MANIFEST.json.txt') -Raw | ConvertFrom-Json
$Manifest | Select-Object product, product_version, release_tag, source_commit, supported_runtime
$Manifest.required_runtime_dependencies | Format-Table package, version, wheel_filename, license -AutoSize
$Manifest.files | Format-Table distributed_path, original_path, size_bytes -AutoSize

# 3. Onaylı kaynak dosyaları yeni yerel klasöre aktarma (taşma/üzerine yazma engelli)
$AppDir = Join-Path $WorkDir 'App'
if ($AppDir -match '^(\\\\|//)' -or (Test-Path -LiteralPath $AppDir)) {
  throw "Hedef yeni bir yerel klasör olmalıdır: $AppDir"
}
New-Item -ItemType Directory -Path $AppDir | Out-Null
$ReviewRoot = (Resolve-Path -LiteralPath $ReviewDir).Path.TrimEnd('\') + '\'
$AppRoot    = (Resolve-Path -LiteralPath $AppDir).Path.TrimEnd('\') + '\'
foreach ($f in $Manifest.files) {
  if ($f.original_path -match '(^|[\\/])\.\.([\\/]|$)|^[\\/]|:' -or
      $f.distributed_path -match '(^|[\\/])\.\.([\\/]|$)|^[\\/]|:') {
    throw "Manifest içinde güvensiz yol: $($f.original_path)"
  }
  $src = [System.IO.Path]::GetFullPath((Join-Path $ReviewRoot $f.distributed_path))
  $dst = [System.IO.Path]::GetFullPath((Join-Path $AppRoot $f.original_path))
  if (-not $src.StartsWith($ReviewRoot, [System.StringComparison]::OrdinalIgnoreCase) -or
      -not $dst.StartsWith($AppRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Yol dışına taşma reddedildi: $($f.original_path)"
  }
  if (Test-Path -LiteralPath $dst) { throw "Üzerine yazma reddedildi: $dst" }
  if ((Get-FileHash -LiteralPath $src -Algorithm SHA256).Hash.ToLower() -ne $f.sha256) {
    throw "SHA-256 uyuşmazlığı: $($f.distributed_path)"
  }
  New-Item -ItemType Directory -Force -Path (Split-Path $dst -Parent) | Out-Null
  Copy-Item -LiteralPath $src -Destination $dst
}

# 4. Onaylı Python 3.13 x64 sanal ortamı oluşturma veya seçme
Set-Location $AppDir
py -3.13 -m venv .venv
$Python = (Resolve-Path '.\.venv\Scripts\python.exe').Path

# 5A. Çevrimdışı Bağımlılık Wheelhouse ile 6 sabitlenmiş paketi kurma:
$DepsDir = Join-Path $WorkDir 'Deps'
(Get-FileHash (Join-Path $WorkDir 'ExcelLens-v3.1.0-Wheelhouse-Windows-x64.zip') -Algorithm SHA256).Hash
Expand-Archive (Join-Path $WorkDir 'ExcelLens-v3.1.0-Wheelhouse-Windows-x64.zip') -DestinationPath $DepsDir
$Wheels = (Resolve-Path (Join-Path $DepsDir 'wheelhouse')).Path
& $Python -m pip --disable-pip-version-check install --no-index --only-binary=:all: --require-hashes --find-links "$Wheels" `
  -r requirements.txt -r requirements-optional.txt -r requirements-explorer.txt

# 5B. Veya kurumun onaylı iç paket deposundan kurma (5A yerine):
# & $Python -m pip --disable-pip-version-check install --index-url "<OnayliIcPaketDeposuURL>" --only-binary=:all: --require-hashes `
#   -r requirements.txt -r requirements-optional.txt -r requirements-explorer.txt

# 6. Doğrulama ve ExcelLens'i başlatma
& $Python -m pip check
& $Python main.py --version
& $Python main.py --check
.\ExcelLens.cmd
```
