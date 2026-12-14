@echo off
setlocal
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
if exist "%~dp0.venv\Scripts\pythonw.exe" (
    start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0main.py" --gui %*
    exit /b 0
)
if not exist "%~dp0.venv\Scripts\python.exe" goto missing
"%~dp0.venv\Scripts\python.exe" "%~dp0main.py" --gui %*
exit /b %errorlevel%
:missing
echo Run Install.ps1 first with Windows x64 CPython 3.15 or 3.13. Once Install.ps1 ile kurulum yapin. 1>&2
exit /b 5
