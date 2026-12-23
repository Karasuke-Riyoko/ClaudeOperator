@echo off
rem Used by the login task: starts worker + dashboard minimized, no browser popup.
cd /d "C:\Users\Asus\ClaudeOperator"
if not exist ".venv\Scripts\python.exe" exit /b 1
.venv\Scripts\python.exe -m workforce.cli backup >nul 2>&1
start "Workforce Worker" /min cmd /c ".venv\Scripts\python.exe -m workforce.cli worker"
start "Workforce Dashboard" /min cmd /c ".venv\Scripts\python.exe -m workforce.cli dashboard"
