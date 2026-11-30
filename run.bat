@echo off
rem Kanpan (stock-agent) launcher for Windows.
rem   run.bat          start the app: first run creates .venv and installs the dependencies,
rem                    then the default browser opens the page
rem   run.bat test     run the tests (extra arguments go to pytest)
rem Keep this file ASCII-only with CRLF line endings: cmd.exe misreads UTF-8 text and LF-only
rem batch files (tests/test_launchers.py checks this). Everything else, including the Chinese
rem messages, lives in scripts\bootstrap.py; the "no Python" message is scripts\no-python.txt.
setlocal
pushd "%~dp0"

set "PY="
py -3 -c "" >nul 2>&1 && set "PY=py -3"
if not defined PY python -c "" >nul 2>&1 && set "PY=python"
if not defined PY (
  chcp 65001 >nul
  type "scripts\no-python.txt"
  echo.
  pause
  popd
  exit /b 1
)

if /i "%~1"=="test" (
  %PY% scripts\bootstrap.py %*
) else (
  %PY% scripts\bootstrap.py --open %*
)
set "CODE=%ERRORLEVEL%"
popd
if not "%CODE%"=="0" pause
exit /b %CODE%
