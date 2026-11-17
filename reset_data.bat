@echo off
rem Start over with the restructured product list (run on the server PC, with the app stopped).
rem Keeps users, settings and machines. Orders, customers, stock and products are replaced. A backup is made first.
cd /d "%~dp0"
if exist venv\Scripts\python.exe (
  venv\Scripts\python.exe reset_data.py
) else (
  python reset_data.py
)
pause
