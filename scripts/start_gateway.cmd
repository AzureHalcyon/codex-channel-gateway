@echo off
setlocal
chcp 65001 >nul
title Codex Channel Gateway
set "PYTHONUTF8=1"
set "PYTHONUNBUFFERED=1"
pushd "%~dp0.."
set "PYTHON=.venv\Scripts\python.exe"
if not exist "%PYTHON%" set "PYTHON=python"
"%PYTHON%" -u -m codex_gateway %*
set "GATEWAY_EXIT=%ERRORLEVEL%"
popd
if not "%GATEWAY_EXIT%"=="0" (
  echo.
  echo Gateway exited with code %GATEWAY_EXIT%. Check the messages above.
  pause
)
exit /b %GATEWAY_EXIT%
