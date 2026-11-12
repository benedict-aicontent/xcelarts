@echo off
rem Reset a forgotten password (run on the server PC). Your data is not touched.
cd /d "%~dp0"
if exist venv\Scripts\python.exe (
  venv\Scripts\python.exe reset_password.py
) else (
  python reset_password.py
)
pause
