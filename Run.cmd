@echo off
setlocal
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
if "%~1"=="" (
    call "%~dp0ExcelLens.cmd"
    exit /b %errorlevel%
)
if exist "%~dp0.venv\Scripts\python.exe" goto venv
goto python
:venv
"%~dp0.venv\Scripts\python.exe" "%~dp0main.py" %*
exit /b %errorlevel%
:python
python.exe -c "import sys; sys.exit(sys.version_info < (3, 12))" >nul 2>nul
if errorlevel 1 goto launcher
python.exe "%~dp0main.py" %*
exit /b %errorlevel%
:launcher
py.exe -3 -c "import sys; sys.exit(sys.version_info < (3, 12))" >nul 2>nul
if errorlevel 1 goto missing
py.exe -3 "%~dp0main.py" %*
exit /b %errorlevel%
:missing
echo Python 3.12 veya ustu bulunamadi. Kurulum icin kurumun IT ekibine basvurun. 1>&2
exit /b 5
