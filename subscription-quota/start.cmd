@echo off
setlocal
set "quota_python=%~dp0..\.venv\Scripts\pythonw.exe"
if not exist "%quota_python%" (
    echo Python virtual environment missing. Create .venv at the repository root and try again.
    pause
    exit /b 1
)
"%quota_python%" -B "%~dp0app.py"
