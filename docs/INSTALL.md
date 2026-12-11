# ExcelLens v3.2.0 — Installation & Deployment Guide (EN / TR)

[English](#english) · [Türkçe](#turkce) · [INSTALL_EN.txt](../INSTALL_EN.txt) · [INSTALL_TR.txt](../INSTALL_TR.txt) · [Product Site](https://furkzel.github.io/excellens/)

---

<a id="english"></a>

## English

### 1. Distribution Artifacts (v3.2.0)

| Artifact | Purpose |
|---|---|
| [`ExcelLens-v3.2.0-Windows.zip`](https://github.com/furkzel/excellens/releases/download/v3.2.0/ExcelLens-v3.2.0-Windows.zip) ([`.sha256`](https://github.com/furkzel/excellens/releases/download/v3.2.0/ExcelLens-v3.2.0-Windows.zip.sha256)) | **Windows Offline Package** — clean runtime source, `Install.ps1`, `ExcelLens.cmd`, and 6 hash-pinned wheels |
| [`ExcelLens-v3.2.0-Source-TXT.zip`](https://github.com/furkzel/excellens/releases/download/v3.2.0/ExcelLens-v3.2.0-Source-TXT.zip) ([`.sha256`](https://github.com/furkzel/excellens/releases/download/v3.2.0/ExcelLens-v3.2.0-Source-TXT.zip.sha256)) | **TXT-Only Source Package** — separate `.txt` files preserving directory hierarchy + `MANIFEST.json.txt`, `INSTALL_EN.txt`, `INSTALL_TR.txt` (zero binaries) |
| [`ExcelLens-v3.2.0-Wheelhouse-Windows-x64.zip`](https://github.com/furkzel/excellens/releases/download/v3.2.0/ExcelLens-v3.2.0-Wheelhouse-Windows-x64.zip) ([`.sha256`](https://github.com/furkzel/excellens/releases/download/v3.2.0/ExcelLens-v3.2.0-Wheelhouse-Windows-x64.zip.sha256)) | **Offline Dependency Wheelhouse** — 6 pinned Windows x64 / Python 3.13 `.whl` packages, `manifest.json`, `SHA256SUMS.txt`, and notices |

### 2. One-Command Offline Installation (`ExcelLens-v3.2.0-Windows.zip`)

```powershell
Expand-Archive .\ExcelLens-v3.2.0-Windows.zip -DestinationPath C:\Approved\ExcelLens
Set-Location C:\Approved\ExcelLens
.\Install.ps1
.\ExcelLens.cmd
```

No administrator privileges, no internet access, and no changes to endpoint protection or PowerShell execution policy are required.

### 3. TXT-Only Source Package + Separate Wheelhouse

See [INSTALL_EN.txt](../INSTALL_EN.txt) for full provisioning commands. After provisioning the reviewed `.txt` files into `C:\Approved\ExcelLens\App` and extracting the wheelhouse to `C:\Approved\ExcelLens\Deps`:

```powershell
Set-Location C:\Approved\ExcelLens\App
.\Install.ps1 -Wheelhouse C:\Approved\ExcelLens\Deps\wheelhouse
.\ExcelLens.cmd
```

---

<a id="turkce"></a>

## Türkçe

### 1. Tek Komutlu Çevrimdışı Kurulum (`ExcelLens-v3.2.0-Windows.zip`)

```powershell
Expand-Archive .\ExcelLens-v3.2.0-Windows.zip -DestinationPath C:\Approved\ExcelLens
Set-Location C:\Approved\ExcelLens
.\Install.ps1
.\ExcelLens.cmd
```

Yönetici yetkisi, internet bağlantısı veya güvenlik duvarı/ilke değişikliği gerekmez.

### 2. Yalnızca TXT Kaynak Paketi + Çevrimdışı Wheelhouse

Ayrıntılı adım adım komutlar için [INSTALL_TR.txt](../INSTALL_TR.txt) dosyasına bakın. İncelenmiş kaynak dosyaları `C:\Approved\ExcelLens\App` klasörüne aldıktan sonra:

```powershell
Set-Location C:\Approved\ExcelLens\App
.\Install.ps1 -Wheelhouse C:\Approved\ExcelLens\Deps\wheelhouse
.\ExcelLens.cmd
```
