# ExcelLens v3.1.0 — Installation & Deployment Guide (EN / TR)

[English](#english) · [Türkçe](#turkce) · [Product Site](https://furkzel.github.io/excellens/) · [v3.1.0 Release](https://github.com/furkzel/excellens/releases/tag/v3.1.0)

---

<a id="english"></a>

## English

### 1. Which Distribution Option to Choose

ExcelLens `v3.1.0` (source commit `6a851dc0f21243d955a7ea09fa5eca81f565fddd`) is published in two options:

| Feature | Option A — Windows Offline ZIP | Option B — Plain Text Source Distribution |
|---|---|---|
| **File** | [`ExcelLens-v3.1.0-Windows.zip`](https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Windows.zip) ([`.sha256`](https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Windows.zip.sha256)) | [`ExcelLens-v3.1.0-Source.txt`](https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Source.txt) ([`.sha256`](https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Source.txt.sha256)) |
| **SHA-256** | `38cc2608611ad2f798b0393e6777b1f22810b3d9d15ec98ce93ae0136211d5ed` | `6039d9ca2274171f7ce00a881e7fe9aa37763e037973b184732ae79742ee4ce6` |
| **What It Contains** | Application source files, `ExcelLens.cmd`, and the 6 pinned offline `.whl` packages | Human-readable UTF-8 plain text with all 78 source/config files, pinned dependency hashes, licenses, and install instructions |
| **Binaries Included?** | Yes (6 `.whl` packages in `wheelhouse/`) | **No** (no `.whl`, `.dll`, `.exe`, `.zip`, or Base64 data) |
| **Self-Contained Offline Install?** | **Yes** | **No** — requires approved source provisioning + approved wheelhouse or internal package index |
| **Best For** | Standard offline installation on Windows x64 where ZIP packages are permitted | Institutional security/source inspection and deployment through approved corporate software channels |

- Choose **Option A (Windows Offline ZIP)** if your organization allows the release ZIP and you want everything needed for offline installation in one package.
- Choose **Option B (Plain Text Source Distribution)** if your organization inspects source code in plain text first or provisions Python source files and binary packages separately through approved internal channels.

---

### 2. Prerequisites

- **Operating System:** Windows x64 (`win_amd64`).
- **Python:** Approved Python **3.13** (64-bit) with `venv` and `pip` enabled (`py -3.13` or `python` on `PATH`).
- **Workspace Folder:** A direct local folder with write access (for example `C:\Approved\ExcelLens`). Avoid network shares (`\\server\share`), mapped network drives, or cloud-synced reparse folders for application execution.
- **No Administrator Privileges Needed:** Installation uses a local `.venv` folder inside your approved application directory and requires no admin rights and no changes to antivirus or endpoint protection.

---

### 3. Installation Steps

#### Option A — From Windows Offline ZIP (`ExcelLens-v3.1.0-Windows.zip`)

1. Download `ExcelLens-v3.1.0-Windows.zip` and `ExcelLens-v3.1.0-Windows.zip.sha256` into your approved folder (for example `C:\Approved\ExcelLens`).
2. Run in PowerShell:

```powershell
Set-Location 'C:\Approved\ExcelLens'
(Get-FileHash .\ExcelLens-v3.1.0-Windows.zip -Algorithm SHA256).Hash
Get-Content .\ExcelLens-v3.1.0-Windows.zip.sha256

Expand-Archive .\ExcelLens-v3.1.0-Windows.zip -DestinationPath .\App
Set-Location .\App

py -3.13 -m venv .venv
$Python = (Resolve-Path '.\.venv\Scripts\python.exe').Path
$Wheels = (Resolve-Path '.\wheelhouse').Path
& $Python -m pip --disable-pip-version-check install --no-index --only-binary=:all: --require-hashes --find-links "$Wheels" `
  -r requirements.txt -r requirements-optional.txt -r requirements-explorer.txt
& $Python -m pip check
& $Python main.py --version
```

#### Option B — From Plain Text Source Distribution (`ExcelLens-v3.1.0-Source.txt`)

1. Verify `ExcelLens-v3.1.0-Source.txt` against its SHA-256 digest (`6039d9ca2274171f7ce00a881e7fe9aa37763e037973b184732ae79742ee4ce6`).
2. Provision the reviewed ExcelLens `v3.1.0` source files (matching the SHA-256 list in Section 6 of `ExcelLens-v3.1.0-Source.txt`) into an approved local directory such as `C:\Approved\ExcelLens\App` using your organization's approved channel.
3. Point `$Wheelhouse` to your organization's approved offline wheel directory containing the 6 pinned wheels, create an isolated `.venv`, and install in PowerShell:

```powershell
Get-FileHash 'C:\Approved\ExcelLens\ExcelLens-v3.1.0-Source.txt' -Algorithm SHA256
Get-Content 'C:\Approved\ExcelLens\ExcelLens-v3.1.0-Source.txt.sha256'

Set-Location 'C:\Approved\ExcelLens\App'
$Wheelhouse = 'C:\Approved\ExcelLens\wheelhouse'

py -3.13 -m venv .venv
$Python = (Resolve-Path '.\.venv\Scripts\python.exe').Path
& $Python -m pip --disable-pip-version-check install --no-index --only-binary=:all: --require-hashes --find-links "$Wheelhouse" `
  -r requirements.txt -r requirements-optional.txt -r requirements-explorer.txt
& $Python -m pip check
& $Python main.py --version
& $Python main.py --check
```

> If your organization uses an approved internal Python package index instead of a local wheel folder, replace `--no-index --find-links "$Wheelhouse"` with `--index-url "<ApprovedInternalIndexUrl>"`.

---

### 4. Offline Dependency Requirements

ExcelLens `v3.1.0` uses **6 pinned runtime dependencies** (listed in `requirements.txt`, `requirements-optional.txt`, and `requirements-explorer.txt`):

| Package | Version | Wheel Filename | SHA-256 | License |
|---|---|---|---|---|
| `defusedxml` | `0.7.1` | `defusedxml-0.7.1-py2.py3-none-any.whl` | `a352e7e428770286cc899e2542b6cdaedb2b4953ff269a210103ec58f6198a61` | PSFL |
| `PySide6-Essentials` | `6.12.1` | `pyside6_essentials-6.12.1-cp310-abi3-win_amd64.whl` | `b5b31abbf2d5c64e8b756d81b198744ef62b0a3c47f0e33ca87523fdd369a9ea` | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only |
| `shiboken6` | `6.12.1` | `shiboken6-6.12.1-cp310-abi3-win_amd64.whl` | `2f1946526681a6b18c5cb9bc3dd40c30d1eb1e074d5ae092ab05ecdd9b50b8ff` | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only |
| `python-calamine` | `0.10.0` | `python_calamine-0.10.0-cp313-cp313-win_amd64.whl` | `dae9518a2201dd1e28c6e50fa599407c29bf39948c28bad25febf09b70460fde` | MIT |
| `openpyxl` | `3.1.5` | `openpyxl-3.1.5-py2.py3-none-any.whl` | `5282c12b107bffeef825f4617dc029afaf41d0ea60823bbb665ef3079dc79de2` | MIT |
| `et_xmlfile` | `2.0.0` | `et_xmlfile-2.0.0-py3-none-any.whl` | `7a91720bc756843502c3b7504c77b8fe44217c85c537d85037f0f536151b2caa` | MIT |

**Important:** `ExcelLens-v3.1.0-Source.txt` is strictly human-readable text. **It cannot by itself install binary dependencies on a computer where those 6 packages are unavailable.** Those packages must be provided via the Option A ZIP `wheelhouse/` or an institutionally approved offline wheelhouse / internal package index.

---

### 5. Application Launch

From your installed application directory (`C:\Approved\ExcelLens\App`):

- **Desktop App (recommended):** Double-click `ExcelLens.cmd` in File Explorer, or run:
  ```powershell
  .\ExcelLens.cmd
  ```
- **Direct Python GUI launch:**
  ```powershell
  .\.venv\Scripts\pythonw.exe .\main.py --gui
  ```
- **Environment check:**
  ```powershell
  .\Run.cmd --check
  ```

---

### 6. Troubleshooting

| Symptom | Cause | What to Do |
|---|---|---|
| `py -3.13` or `python` is not recognized | Python 3.13 is not installed or not on `PATH` | Ask IT to provision Python 3.13 (x64) or call the full path to `python.exe` (e.g. `C:\Program Files\Python313\python.exe -m venv .venv`). |
| `pip install` fails with `Could not find a version` or hash mismatch | Wrong Python version/architecture (e.g. 32-bit or 3.12), or missing/modified wheel in `$Wheelhouse` | Confirm `python -c "import struct, sys; print(sys.version, struct.calcsize('P')*8)"` shows `3.13` and `64`, and verify wheel SHA-256 values against Section 4. |
| Workbook fails to open (`UNC` / `reparse-point` / encrypted / `.xls`) | ExcelLens blocks network/cloud-synced paths by security policy and only reads unencrypted `.xlsx` / `.xlsm` files | Copy the `.xlsx` or `.xlsm` file to a direct local folder (such as `C:\Approved\Workbooks\`) and retry. |
| Corporate proxy/security blocks `.zip` download | Company policy restricts executable or archive downloads | Use `ExcelLens-v3.1.0-Source.txt` (Option B) for security review and request IT provisioning through approved internal channels. Never rename file extensions to bypass security controls. |

---

### 7. Institutional Approval Requirements

- ExcelLens is proprietary software (**All Rights Reserved**; see [LICENSE](../LICENSE)).
- Deployment inside a corporate or institutional environment must follow your organization's IT, software asset, and cybersecurity approval process.
- Use only official release hashes and institutionally approved transfer channels. Do not disable endpoint protection, request unnecessary administrator privileges, or alter file extensions to bypass filtering.

---

<a id="turkce"></a>

## Türkçe

### 1. Hangi Dağıtım Seçeneğini Seçmelisiniz?

ExcelLens `v3.1.0` (kaynak commit `6a851dc0f21243d955a7ea09fa5eca81f565fddd`) iki farklı dağıtım seçeneğiyle sunulur:

| Özellik | Seçenek A — Windows Çevrimdışı ZIP | Seçenek B — Düz Metin Kaynak Dağıtımı |
|---|---|---|
| **Dosya** | [`ExcelLens-v3.1.0-Windows.zip`](https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Windows.zip) ([`.sha256`](https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Windows.zip.sha256)) | [`ExcelLens-v3.1.0-Source.txt`](https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Source.txt) ([`.sha256`](https://github.com/furkzel/excellens/releases/download/v3.1.0/ExcelLens-v3.1.0-Source.txt.sha256)) |
| **SHA-256** | `38cc2608611ad2f798b0393e6777b1f22810b3d9d15ec98ce93ae0136211d5ed` | `6039d9ca2274171f7ce00a881e7fe9aa37763e037973b184732ae79742ee4ce6` |
| **İçeriği** | Uygulama kaynak kodu, `ExcelLens.cmd` ve 6 sabitlenmiş çevrimdışı `.whl` paketi | Tüm 78 kaynak/ayar dosyasını, sabit bağımlılık hash'lerini, lisansları ve kurulum adımlarını içeren okunabilir UTF-8 düz metin |
| **İkili (Binary) Paket İçerir mi?** | Evet (`wheelhouse/` içinde 6 `.whl` paketi) | **Hayır** (`.whl`, `.dll`, `.exe`, `.zip` veya Base64 veri içermez) |
| **Tek Başına Çevrimdışı Kurulum** | **Evet** | **Hayır** — onaylı kaynak aktarımı ve onaylı wheelhouse/iç paket deposu gerekir |
| **Ne Zaman Seçilir?** | Kurumunuz ZIP arşivine izin veriyorsa standart tek paket çevrimdışı kurulum için | Kurum içi güvenlik/kod incelemesi ve onaylı dağıtım kanallarından kurulum için |

- Kurumunuz ZIP indirmeye izin veriyorsa ve tek pakette çevrimdışı kurulum istiyorsanız **Seçenek A (Windows Çevrimdışı ZIP)** kullanın.
- Kurumunuz önce kaynak kodu düz metin olarak incelemek veya kaynak dosyalar ile bağımlılık paketlerini onaylı iç kanallardan ayrı ayrı sağlamak istiyorsa **Seçenek B (Düz Metin Kaynak Dağıtımı)** kullanın.

---

### 2. Ön Koşullar

- **İşletim Sistemi:** Windows x64 (`win_amd64`).
- **Python:** `venv` ve `pip` içeren onaylı **Python 3.13** (64-bit).
- **Çalışma Klasörü:** Yazma izninizin olduğu doğrudan yerel bir klasör (örneğin `C:\Approved\ExcelLens`). Uygulama için ağ paylaşımları (`\\sunucu\paylasim`), eşlenmiş ağ sürücüleri veya bulut eşitlemeli klasörler kullanmayın.
- **Yönetici Yetkisi Gerekmez:** Kurulum yalnızca yerel `.venv` klasöründe yapılır; yönetici (Administrator) yetkisi veya antivirüs/EDR ayar değişikliği gerektirmez.

---

### 3. Kurulum Adımları

#### Seçenek A — Windows Çevrimdışı ZIP ile (`ExcelLens-v3.1.0-Windows.zip`)

1. `ExcelLens-v3.1.0-Windows.zip` ve `ExcelLens-v3.1.0-Windows.zip.sha256` dosyalarını onaylı yerel klasörünüze (ör. `C:\Approved\ExcelLens`) indirin.
2. PowerShell'de aşağıdaki komutları çalıştırın:

```powershell
Set-Location 'C:\Approved\ExcelLens'
(Get-FileHash .\ExcelLens-v3.1.0-Windows.zip -Algorithm SHA256).Hash
Get-Content .\ExcelLens-v3.1.0-Windows.zip.sha256

Expand-Archive .\ExcelLens-v3.1.0-Windows.zip -DestinationPath .\App
Set-Location .\App

py -3.13 -m venv .venv
$Python = (Resolve-Path '.\.venv\Scripts\python.exe').Path
$Wheels = (Resolve-Path '.\wheelhouse').Path
& $Python -m pip --disable-pip-version-check install --no-index --only-binary=:all: --require-hashes --find-links "$Wheels" `
  -r requirements.txt -r requirements-optional.txt -r requirements-explorer.txt
& $Python -m pip check
& $Python main.py --version
```

#### Seçenek B — Düz Metin Kaynak Dağıtımı ile (`ExcelLens-v3.1.0-Source.txt`)

1. `ExcelLens-v3.1.0-Source.txt` dosyasının SHA-256 değerini (`6039d9ca2274171f7ce00a881e7fe9aa37763e037973b184732ae79742ee4ce6`) doğrulayın.
2. İncelenmiş ExcelLens `v3.1.0` kaynak dosyalarını (`ExcelLens-v3.1.0-Source.txt` Bölüm 6'daki SHA-256 listesiyle eşleşecek şekilde) kurumun onayladığı kanal üzerinden `C:\Approved\ExcelLens\App` gibi yerel bir klasöre yerleştirin.
3. `$Wheelhouse` değişkenini 6 sabit wheel paketini içeren onaylı çevrimdışı klasöre yönlendirip PowerShell'de yalıtılmış sanal ortam kurun:

```powershell
Get-FileHash 'C:\Approved\ExcelLens\ExcelLens-v3.1.0-Source.txt' -Algorithm SHA256
Get-Content 'C:\Approved\ExcelLens\ExcelLens-v3.1.0-Source.txt.sha256'

Set-Location 'C:\Approved\ExcelLens\App'
$Wheelhouse = 'C:\Approved\ExcelLens\wheelhouse'

py -3.13 -m venv .venv
$Python = (Resolve-Path '.\.venv\Scripts\python.exe').Path
& $Python -m pip --disable-pip-version-check install --no-index --only-binary=:all: --require-hashes --find-links "$Wheelhouse" `
  -r requirements.txt -r requirements-optional.txt -r requirements-explorer.txt
& $Python -m pip check
& $Python main.py --version
& $Python main.py --check
```

> Kurumunuz yerel wheel klasörü yerine onaylı bir iç Python paket deposu kullanıyorsa `--no-index --find-links "$Wheelhouse"` yerine `--index-url "<OnayliIcPaketDeposuURL>"` kullanın.

---

### 4. Çevrimdışı Bağımlılık Gereksinimleri

ExcelLens `v3.1.0` çalışması için **6 sabitlenmiş bağımlılık** (`requirements.txt`, `requirements-optional.txt`, `requirements-explorer.txt`) gereklidir:

| Paket | Sürüm | Wheel Dosyası | SHA-256 | Lisans |
|---|---|---|---|---|
| `defusedxml` | `0.7.1` | `defusedxml-0.7.1-py2.py3-none-any.whl` | `a352e7e428770286cc899e2542b6cdaedb2b4953ff269a210103ec58f6198a61` | PSFL |
| `PySide6-Essentials` | `6.12.1` | `pyside6_essentials-6.12.1-cp310-abi3-win_amd64.whl` | `b5b31abbf2d5c64e8b756d81b198744ef62b0a3c47f0e33ca87523fdd369a9ea` | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only |
| `shiboken6` | `6.12.1` | `shiboken6-6.12.1-cp310-abi3-win_amd64.whl` | `2f1946526681a6b18c5cb9bc3dd40c30d1eb1e074d5ae092ab05ecdd9b50b8ff` | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only |
| `python-calamine` | `0.10.0` | `python_calamine-0.10.0-cp313-cp313-win_amd64.whl` | `dae9518a2201dd1e28c6e50fa599407c29bf39948c28bad25febf09b70460fde` | MIT |
| `openpyxl` | `3.1.5` | `openpyxl-3.1.5-py2.py3-none-any.whl` | `5282c12b107bffeef825f4617dc029afaf41d0ea60823bbb665ef3079dc79de2` | MIT |
| `et_xmlfile` | `2.0.0` | `et_xmlfile-2.0.0-py3-none-any.whl` | `7a91720bc756843502c3b7504c77b8fe44217c85c537d85037f0f536151b2caa` | MIT |

**Önemli Not:** `ExcelLens-v3.1.0-Source.txt` yalnızca okunabilir kaynak metin dosyasıdır. **Bu paketlerin bulunmadığı bir bilgisayarda ikili (binary) bağımlılıkları tek başına kuramaz.** Bağımlılıklar Seçenek A ZIP içindeki `wheelhouse/` klasöründen veya kurumca onaylı bir çevrimdışı wheelhouse / iç paket deposundan sağlanmalıdır.

---

### 5. Uygulamayı Başlatma

Kurulum yaptığınız uygulama klasöründen (`C:\Approved\ExcelLens\App`):

- **Masaüstü Arayüzü (önerilen):** Dosya Gezgini'nde `ExcelLens.cmd` dosyasına çift tıklayın veya PowerShell'de çalıştırın:
  ```powershell
  .\ExcelLens.cmd
  ```
- **Doğrudan Python ile başlatma:**
  ```powershell
  .\.venv\Scripts\pythonw.exe .\main.py --gui
  ```
- **Ortam denetimi:**
  ```powershell
  .\Run.cmd --check
  ```

---

### 6. Sorun Giderme

| Sorun | Olası Neden | Çözüm |
|---|---|---|
| `py -3.13` veya `python` komutu tanınmıyor | Python 3.13 kurulu değil veya `PATH` içinde değil | IT ekibinden Python 3.13 (x64) sağlamasını isteyin veya `python.exe` tam yolunu kullanın (ör. `C:\Program Files\Python313\python.exe -m venv .venv`). |
| `pip install` aşamasında paket bulunamadı veya hash hatası | Yanlış Python sürümü/mimarisi (ör. 32-bit veya 3.12) ya da `$Wheelhouse` içinde eksik/değişmiş wheel | `python -c "import struct, sys; print(sys.version, struct.calcsize('P')*8)"` çıktısının `3.13` ve `64` olduğunu doğrulayın; wheel SHA-256 değerlerini Bölüm 4 ile karşılaştırın. |
| Çalışma kitabı açılmıyor (`UNC`, `reparse-point`, şifreli veya `.xls`) | Güvenlik politikası ağ/bulut klasörlerini engeller ve yalnızca şifresiz `.xlsx` / `.xlsm` desteklenir | `.xlsx` veya `.xlsm` dosyasını doğrudan yerel bir klasöre (ör. `C:\Approved\CalismaKitaplari\`) kopyalayıp tekrar deneyin. |
| Kurum ağı `.zip` indirmesini engelliyor | Şirket politikası arşiv dosyalarını kısıtlıyor | Güvenlik incelemesi için `ExcelLens-v3.1.0-Source.txt` (Seçenek B) kullanın ve kurulumu onaylı iç kanallardan talep edin. Güvenlik kontrollerini aşmak için dosya uzantısı değiştirmeyin. |

---

### 7. Kurumsal Onay Gereksinimleri

- ExcelLens telif hakkı saklı özel yazılımdır (**All Rights Reserved**; bkz. [LICENSE](../LICENSE)).
- Şirket veya kurum ortamında kullanım, kurumun IT, yazılım varlık ve bilgi güvenliği onay süreçlerine tabidir.
- Yalnızca yayımlanan resmi SHA-256 özetlerini ve kurum onaylı aktarım kanallarını kullanın; uç nokta korumasını devre dışı bırakmayın ve yönetici yetkisi gerektiren değişiklikler yapmayın.
