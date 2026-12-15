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

