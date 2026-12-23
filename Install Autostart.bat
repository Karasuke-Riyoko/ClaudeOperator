@echo off
rem Run once. Starts the worker + dashboard (minimized) every time you log in.
schtasks /Create /SC ONLOGON /TN "WorkforceOS" /TR "\"C:\Users\Asus\ClaudeOperator\Start Workforce Background.bat\"" /RL LIMITED /F
if %errorlevel%==0 (echo Done. It will start at next login. To remove: schtasks /Delete /TN WorkforceOS /F) else (echo Failed - try right-click, Run as administrator.)
pause
