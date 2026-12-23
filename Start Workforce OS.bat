@echo off
title Workforce OS - Mission Control
cd /d "C:\Users\Asus\ClaudeOperator"
if not exist ".venv\Scripts\python.exe" (
  echo Missing .venv - run: python -m venv .venv ^&^& .venv\Scripts\pip install -r requirements.txt
  pause
  exit /b 1
)
echo Backing up database...
.venv\Scripts\python.exe -m workforce.cli backup
if exist "data\STOP" del "data\STOP"
echo Starting worker in a new window (press STOP in the dashboard Safety tab, or create data\STOP, to stop it)...
start "Workforce Worker" cmd /k ".venv\Scripts\python.exe -m workforce.cli worker"
echo Starting Mission Control at http://127.0.0.1:8765/  (close this window to stop)
.venv\Scripts\python.exe -m workforce.cli dashboard --open
pause
