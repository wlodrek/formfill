@echo off
rem FormFill for Windows: double-click to start the local app (http://127.0.0.1:8765).
rem The first start creates .venv next to this file and installs FormFill (needs Python 3.10+).
rem Claude-powered mapping: set ANTHROPIC_API_KEY=... before starting; otherwise the offline mode is used.
setlocal EnableExtensions
chcp 65001 >nul
set "PYTHONUTF8=1"
cd /d "%~dp0"

set "VENV_PY=%~dp0.venv\Scripts\python.exe"
if exist "%VENV_PY%" (
  "%VENV_PY%" -c "import formfill.ui, formfill.lexicon" >nul 2>nul && goto run
)

set "PY="
where py >nul 2>nul && py -3 -c "import sys; assert sys.hexversion >= 0x30A0000" >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && python -c "import sys; assert sys.hexversion >= 0x30A0000" >nul 2>nul && set "PY=python"
if not defined PY goto nopython

echo [FormFill] Preparing .venv (one time, about 1-2 minutes)...
if not exist "%VENV_PY%" %PY% -m venv .venv || goto fail
"%VENV_PY%" -m pip install --disable-pip-version-check -q -e . || goto fail

:run
"%VENV_PY%" -m formfill.cli ui %*
if errorlevel 1 pause
exit /b

:nopython
echo [FormFill] Python 3.10 or newer was not found.
echo   Install it from https://www.python.org/downloads/windows/  (tick "Add python.exe to PATH")
echo   or in a terminal:  winget install Python.Python.3.12
echo   Then double-click FormFill.bat again.
pause
exit /b 1

:fail
echo [FormFill] Installation failed - see the messages above.
pause
exit /b 1
