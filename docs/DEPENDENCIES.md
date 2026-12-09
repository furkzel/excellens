# Çevrimdışı bağımlılıklar

| Wheel | Sürüm | Grup | Platform / ABI | Asgari Python | Wheel lisans beyanı |
|---|---|---|---|---|---|
| defusedxml | 0.7.1 | core | py2.py3-none-any | 2.7, 3.0–3.4 hariç | PSFL |
| openpyxl | 3.1.5 | optional | py2.py3-none-any | 3.8 | MIT |
| et_xmlfile | 2.0.0 | optional | py3-none-any | 3.8 | MIT |
| sqlglot | 27.0.0 | sql | py3-none-any | 3.9 | MIT |
| duckdb | 2.0.1 | v2-engine | cp312-abi3-win_amd64 | 3.11+ | Apache-2.0 |
| polars | 2.2.0 | v2-engine | py3-none-any | 3.11+ | MIT |
| polars-runtime-32 | 2.2.0 | v2-engine | cp311-abi3-win_amd64 | 3.11+ | MIT |
| pyarrow | 26.0.1 | v2-arrow | cp313-cp313-win_amd64 | 3.11+ | Apache-2.0 |
| fastexcel | 0.22.0 | v2-experimental | cp311-abi3-win_amd64 | 3.11+ | MIT |

ExcelLens targets Python 3.12+, **however for V2 (`2.0.0-rc1`) the only completely verified runtime & wheelhouse matrix is Windows x64 + CPython 3.13 (`3.13-win_amd64`, validated on Python 3.13.17 x64)** because the bundled `pyarrow==26.0.1` wheel is ABI-tagged `cp313-cp313-win_amd64`. Kurulum çevrimdışı Python `.venv` içinde `wheelhouse/manifest.json`, `wheelhouse/SHA256SUMS.txt` ve hash sabitlemeli `requirements*.txt` dosyalarıyla yapılır:

- **requirements.txt**: güvenli XML çekirdeği (`defusedxml`).
- **requirements-optional.txt**: XLSX yazıcı ve geçişli bağımlılığı (`openpyxl`, `et_xmlfile`).
- **requirements-sql.txt**: isteğe bağlı statik SQL Server sorgu ayrıştırması (`sqlglot`).
- **requirements-v2.txt**: V2 yüksek performanslı yerel veri motorları (`duckdb`, `polars`, `polars-runtime-32`).
- **requirements-arrow.txt**: DuckDB ↔ Polars veri değişimi ve Arrow bellek katmanı için `pyarrow==26.0.1` (`duckdb==2.0.1`, `polars.DataFrame` kaydı sırasında `pyarrow` gerektirdiği için V2 veri değişim tekerleği olarak zorunludur).
- **requirements-experimental.txt** *(Varsayılan Kurulum Dışı — İsteğe Bağlı)*: deneysel Rust/Calamine okuyucu değerlendirmesi için `fastexcel==0.22.0`. Varsayılan kurumsal kurulum (`requirements.txt`, `requirements-optional.txt`, `requirements-sql.txt`, `requirements-v2.txt`, `requirements-arrow.txt` — **8 varsayılan wheel**) `fastexcel` olmadan kurulur; varsayılan ve kanonik tek güvenli yol `defusedxml`/expat akışıdır.
- **Statik VBA denetimi (`src/vba_reader.py`)**: Sıfır harici bağımlılıklı saf Python MS-CFB + MS-OVBA RLE okuyucu kullanır (`oletools` gerekmez).
- **Diğer Python sürümleri (3.12 / 3.14 / 3.15)**: Bu makinede yalnızca Windows x64 CPython 3.13 (`3.13-win_amd64`) üzerinde tam V2 çevrimdışı wheelhouse doğrulanmıştır; farklı Python sürümleri için uyumlu `pyarrow` wheel’i ayrıca doğrulanmadan destek beyan edilmez.
