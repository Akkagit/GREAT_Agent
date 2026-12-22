@echo off
setlocal
set "python=%~dp0..\.venv\Scripts\python.exe"
if not exist "%python%" (
    echo GREAT Agent Python environment was not found. Please check the server installation.
    pause
    exit /b 1
)
set "option="
if /i "%~1"=="--remove" set "option=--remove"
"%python%" -I -S "%~dp0set_deepseek_key.py" %option%
if errorlevel 1 (
    echo Unable to open the GREAT DeepSeek settings. Check the Python installation and Tk support.
    pause
    exit /b 1
)
