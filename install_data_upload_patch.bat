@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PYTHONNOUSERSITE=1"
set "PHM_UPLOAD_PROJECT="
if exist "%~dp0..\manage.py" set "PHM_UPLOAD_PROJECT=%~dp0.."
if exist "%~dp0manage.py" set "PHM_UPLOAD_PROJECT=%~dp0"
if not defined PHM_UPLOAD_PROJECT set /p "PHM_UPLOAD_PROJECT=Enter project folder (contains manage.py): "
set "PHM_UPLOAD_PROJECT=%PHM_UPLOAD_PROJECT:"=%"
set "PHM_UPLOAD_PYTHON=%PHM_UPLOAD_PROJECT%\runtime\python310\python.exe"
if not exist "%PHM_UPLOAD_PYTHON%" set "PHM_UPLOAD_PYTHON=%PHM_UPLOAD_PROJECT%\.venv\Scripts\python.exe"
if not exist "%PHM_UPLOAD_PYTHON%" (
    echo Project Python not found.
    pause
    exit /b 1
)
echo Stop PHM before installing this patch. No network is used.
"%PHM_UPLOAD_PYTHON%" "%~dp0install_data_upload_patch.py" --project "%PHM_UPLOAD_PROJECT%" %*
set "PHM_UPLOAD_RESULT=%errorlevel%"
pause
exit /b %PHM_UPLOAD_RESULT%
