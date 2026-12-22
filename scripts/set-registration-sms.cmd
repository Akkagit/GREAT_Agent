@echo off
setlocal
set "python=%~dp0..\.venv\Scripts\python.exe"
if not exist "%python%" (
    echo GREAT Agent Python environment was not found.
    pause
    exit /b 1
)
"%python%" -I "%~dp0set_registration_sms.py"
if errorlevel 1 (
    echo Could not open SMS settings. Check the Python environment and Tk support.
    pause
    exit /b 1
)
