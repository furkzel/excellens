@echo off
setlocal
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
if exist "%~dp0.venv\Scripts\pythonw.exe" (
    start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0main.py" --gui %*
    exit /b 0
)
if exist "%~dp0.venv\Scripts\python.exe" (
    "%~dp0.venv\Scripts\python.exe" "%~dp0main.py" --gui %*
    exit /b %errorlevel%
)
pythonw.exe -c "import sys; sys.exit(sys.version_info < (3, 12))" >nul 2>nul
if not errorlevel 1 (
    start "" pythonw.exe "%~dp0main.py" --gui %*
    exit /b 0
)
pyw.exe -3 -c "import sys; sys.exit(sys.version_info < (3, 12))" >nul 2>nul
if not errorlevel 1 (
    start "" pyw.exe -3 "%~dp0main.py" --gui %*
    exit /b 0
)
echo Python 3.12 veya ustu bulunamadi. Kurulum icin README.md dosyasina bakin. 1>&2
exit /b 5
