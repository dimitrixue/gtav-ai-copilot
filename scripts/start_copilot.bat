@echo off
setlocal EnableExtensions

pushd "%~dp0.." >nul 2>&1
if errorlevel 1 goto bad_dir
set "REPO_DIR=%CD%"
popd >nul 2>&1

set "VENV_PY=%REPO_DIR%\.venv\Scripts\python.exe"
set "VENV_PYW=%REPO_DIR%\.venv\Scripts\pythonw.exe"
set "ENTRY=%REPO_DIR%\copilot_app\overlay_ui.py"

if not exist "%ENTRY%" goto missing_entry

set "USE_WINDOWLESS=0"
set "NO_PAUSE=0"

:scan_args
if "%~1"=="" goto dispatch
if /I "%~1"=="--windowless" set "USE_WINDOWLESS=1"
if /I "%~1"=="--no-pause" set "NO_PAUSE=1"
if /I "%~1"=="--self-test" set "NO_PAUSE=1"
shift
goto scan_args

:dispatch
if "%USE_WINDOWLESS%"=="1" goto run_windowless
if exist "%VENV_PY%" goto run_venv
goto run_system

:run_windowless
if exist "%VENV_PYW%" (
    start "" "%VENV_PYW%" "%ENTRY%" %*
    exit /b 0
)
if exist "%VENV_PY%" (
    start "" "%VENV_PY%" "%ENTRY%" %*
    exit /b 0
)
goto run_system

:run_venv
"%VENV_PY%" "%ENTRY%" %*
goto check_exit

:run_system
where python >nul 2>&1
if errorlevel 1 goto no_python
python "%ENTRY%" %*
goto check_exit

:check_exit
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo [ERROR] GTA V AI Copilot exited with code %EXIT_CODE%.
    echo [INFO] Check "%REPO_DIR%\.runtime\copilot_error.log" for traceback details.
    if "%NO_PAUSE%"=="0" pause
)
exit /b %EXIT_CODE%

:bad_dir
echo [ERROR] Failed to resolve gtav-ai-copilot directory from "%~dp0".
pause
exit /b 1

:missing_entry
echo [ERROR] Entry script not found: "%ENTRY%"
pause
exit /b 1

:no_python
echo [ERROR] Neither .venv\Scripts\python.exe nor system python.exe was found.
echo Please create a virtual environment in "%REPO_DIR%" first:
echo   python -m venv .venv
echo   .venv\Scripts\pip install -r requirements.txt
if "%NO_PAUSE%"=="0" pause
exit /b 1
