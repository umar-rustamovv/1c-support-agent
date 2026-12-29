@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe py -m venv .venv || exit /b 1
.venv\Scripts\python -m pip install -q --disable-pip-version-check -r requirements.txt || exit /b 1
.venv\Scripts\python -m agent check
pause
