@echo off
rem Start XcelArts on the server PC. Other computers open the address printed below in a browser.
cd /d "%~dp0"

rem A venv copied from another folder (or a half-finished one) is rebuilt automatically.
if exist venv\Scripts\python.exe (
  venv\Scripts\python.exe -c "print(1)" >nul 2>nul
  if errorlevel 1 rmdir /s /q venv
)
if not exist venv\Scripts\python.exe (
  echo First run: setting up...
  python -m venv venv
  if errorlevel 1 (
    echo.
    echo Python was not found. Install Python 3.12 or 3.13 from python.org ^(tick "Add python.exe to PATH"^), then run this again.
    pause
    exit /b 1
  )
)

venv\Scripts\python.exe -c "import flask, openpyxl, waitress" >nul 2>nul
if errorlevel 1 (
  echo Installing required packages ^(needs internet, one time only^)...
  venv\Scripts\python.exe -m pip install -r requirements.txt
  if errorlevel 1 (
    echo.
    echo Could not install the packages. Check the internet connection and run this again.
    pause
    exit /b 1
  )
)

venv\Scripts\python.exe app.py
pause
