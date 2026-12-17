@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PYTHONNOUSERSITE=1"
set "PHM_ENGINE_PROJECT="
if exist "%~dp0..\manage.py" set "PHM_ENGINE_PROJECT=%~dp0.."
if exist "%~dp0manage.py" set "PHM_ENGINE_PROJECT=%~dp0"
if not defined PHM_ENGINE_PROJECT set /p "PHM_ENGINE_PROJECT=Enter PHM project folder (contains manage.py): "
set "PHM_ENGINE_PROJECT=%PHM_ENGINE_PROJECT:"=%"
set "PHM_ENGINE_PYTHON=%PHM_ENGINE_PROJECT%\runtime\python310\python.exe"
if not exist "%PHM_ENGINE_PYTHON%" set "PHM_ENGINE_PYTHON=%PHM_ENGINE_PROJECT%\.venv\Scripts\python.exe"
if not exist "%PHM_ENGINE_PYTHON%" (
    echo Project Python not found. Check the project folder.
    pause
    exit /b 1
)
echo Stop PHM before installation. No network is used.
"%PHM_ENGINE_PYTHON%" "%~dp0install_engine_patch.py" --project "%PHM_ENGINE_PROJECT%" %*
set "PHM_ENGINE_RESULT=%errorlevel%"
echo.
echo Installation finished. Please read the result above before restarting PHM.
pause
exit /b %PHM_ENGINE_RESULT%
