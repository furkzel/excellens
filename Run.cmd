@echo off
setlocal
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
if not "%~1"=="" goto cli
call "%~dp0ExcelLens.cmd"
exit /b %errorlevel%
:cli
if exist "%~dp0.venv\Scripts\python.exe" goto venv
goto python
:venv
"%~dp0.venv\Scripts\python.exe" "%~dp0main.py" %*
exit /b %errorlevel%
:python
echo Run Install.ps1 first with Windows x64 CPython 3.15 or 3.13. Once Install.ps1 ile kurulum yapin. 1>&2
exit /b 5
