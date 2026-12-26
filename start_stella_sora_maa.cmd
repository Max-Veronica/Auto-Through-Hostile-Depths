@echo off
setlocal EnableExtensions
cd /d "%~dp0"
set "PYTHONUTF8=1"

rem One-click launcher. Extra arguments are forwarded to stella_sora_maa.py.
rem Uses the project-local runtime\python by default; no external SSAH needed.
rem Set STELLASORAMAA_PYTHON only if you deliberately want another interpreter.
if defined STELLASORAMAA_PYTHON (
    set "PY=%STELLASORAMAA_PYTHON%"
) else (
    set "PY=%~dp0runtime\python\python.exe"
)
if not defined PY (
    echo [ERROR] Project runtime Python not found. Set STELLASORAMAA_PYTHON or restore runtime\python.
    if not defined STELLASORAMAA_NO_PAUSE pause
    exit /b 2
)
if not exist "%PY%" (
    echo [ERROR] Python does not exist: "%PY%"
    if not defined STELLASORAMAA_NO_PAUSE pause
    exit /b 2
)

echo [StellaSoraMaa] Python: "%PY%"
echo [StellaSoraMaa] Workdir: "%CD%"
"%PY%" -X utf8 "%~dp0stella_sora_maa.py" %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" echo [StellaSoraMaa] Stopped with exit code %RC%. See the log in data\runs.
if not defined STELLASORAMAA_NO_PAUSE pause
exit /b %RC%
