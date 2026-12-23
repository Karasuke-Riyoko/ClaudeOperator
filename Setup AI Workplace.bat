@echo off
title AI Workplace - Setup Check
cd /d "C:\Users\Asus\ClaudeOperator"
if not exist ".venv\Scripts\python.exe" (
  echo Creating .venv ...
  python -m venv .venv || (echo Install Python 3.11+ first & pause & exit /b 1)
)
.venv\Scripts\pip install -q -r requirements.txt
.venv\Scripts\python.exe -m workforce.setup_wizard
echo.
echo Full report: data\setup_report.md
pause
