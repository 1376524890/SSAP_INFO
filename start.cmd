@echo off
setlocal
where py.exe >nul 2>nul
if not errorlevel 1 (
    py -3 "%~dp0scripts\start.py" %*
    exit /b
)
where python.exe >nul 2>nul
if errorlevel 1 (
    echo Python 3.10 or newer is required. 1>&2
    exit /b 1
)
python "%~dp0scripts\start.py" %*
exit /b
