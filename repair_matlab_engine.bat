@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PYTHONNOUSERSITE=1"
set "PHM_ENGINE_PYTHON=%~dp0runtime\python310\python.exe"
if not exist "%PHM_ENGINE_PYTHON%" set "PHM_ENGINE_PYTHON=%~dp0.venv\Scripts\python.exe"
if not exist "%PHM_ENGINE_PYTHON%" (
    echo Project Python not found. Extract this patch into the project root.
    pause
    exit /b 1
)
echo Stop PHM before repairing Engine. This operation uses local files only.
"%PHM_ENGINE_PYTHON%" phm_engine_repair.py --interactive --verify-startup %*
set "PHM_ENGINE_RESULT=%errorlevel%"
echo.
echo Result report: logs\matlab-engine-repair-result.json
echo Detailed log: logs\matlab-engine-setup.log
pause
exit /b %PHM_ENGINE_RESULT%
