# ExcelLens

[![PyPI](https://img.shields.io/pypi/v/excellens)](https://pypi.org/project/excellens/) ![Windows x64](https://img.shields.io/badge/Windows-x64-344644) ![CPython](https://img.shields.io/badge/CPython-3.13%20%7C%203.15-236450)

**Excel shows you the cells. ExcelLens reveals the system behind them.**

ExcelLens is a local, read-only desktop application for understanding unfamiliar workbooks. Actuarial and finance teams can trace reporting inputs. Auditors and analysts can inspect structure and data quality before deciding what to verify.

![Overview of a sample workbook in ExcelLens 4.0.2](docs/screenshots/v402_overview.png)

## Install 4.1.0

Use PowerShell in a fresh folder with standard 64-bit Windows CPython 3.13 or 3.15 (GIL enabled). Check `python --version` first.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install excellens==4.1.0
.\.venv\Scripts\excellens-gui.exe
```

pip installs the matching native wheel and third-party dependencies. [Offline installation, upgrade and engine verification](docs/installation.md)

## Shared folders

Open workbooks from authorized Windows file shares by mapped drive or UNC path. ExcelLens reads them with your Windows permissions and never changes the source. New exports can go to a share, but existing files there are never replaced. Caches and temporary files stay on the local disk. WebDAV, SharePoint and OneDrive locations are not supported.

## Five workspaces

- **[Overview](docs/screenshots/v402_overview.png)** Compare sheet sizes and coverage before choosing where to start.
- **[Explorer · Worksheet](docs/screenshots/v402_explorer.png)** Filter and sort a working view without changing the source.
- **[Architecture X-Ray](docs/screenshots/v402_xray.png)** Locate dense blocks and gaps on a spatial map of the sheet.
- **[Dependencies](docs/screenshots/v402_dependencies.png)** Follow supported formula references across worksheets.
- **[Data Studio](docs/screenshots/v402_studio.png)** Profile columns, inspect missing values and extract supported selections.

All five views show the same synthetic underwriting workbook in 4.0.2 with native processing enabled. The Python desktop uses a Rust engine. Restricted content, unsupported formulas and resource limits can leave results incomplete. Review coverage before drawing conclusions. Inspection provides no audit assurance.

## Reconstruction Blueprint

**Reconstruction Blueprint** on the Overview page, or in the Extract Data dialog, saves one ZIP that describes how the open workbook is built: cell layout, formula patterns, dependencies and key relationships. A developer or an AI assistant can use it to build a synthetic version. You can add up to eight related workbooks.

The package leaves out original values, names, headers, paths, macro code, query code and connection details. It is created offline. Privacy filtering cannot guarantee anonymity, so review the package before sharing it. `validation/coverage.json` in the package lists what is missing. VBA and Power Query code, and DAX measures, are not exported.

![Reconstruction Blueprint dialog in ExcelLens 4.1.0](docs/screenshots/v410_blueprint.png)

## Documentation

[English](https://furkzel.github.io/excellens/) · [Türkçe](https://furkzel.github.io/excellens/tr.html) · [Release history](CHANGELOG.md) · [Legacy packaging](release/BUILD.md) · [Archived installation](INSTALL_EN.txt) · [Eski kurulum](INSTALL_TR.txt)

Proprietary, all rights reserved. See [LICENSE](LICENSE), [third-party](THIRD_PARTY_NOTICES.txt), [native](NATIVE_THIRD_PARTY_NOTICES.txt), [Rust](RUST_LIBRARY_NOTICES.txt), [Calamine](CALAMINE_NOTICES.txt), [GPL](GPL-3.0.txt) and [LGPL](LGPL-3.0.txt) notices.
