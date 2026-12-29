@echo off
cd /d "%~dp0"
.venv\Scripts\python -m agent chat --demo
pause
