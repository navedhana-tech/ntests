@echo off
rem The ntests command: the backend's command line (python -m ntests); the .venv setup.ps1 makes, if any
setlocal
set "PYTHONPATH=%~dp0;%PYTHONPATH%"
set "PY=python"
if exist "%~dp0..\.venv\Scripts\python.exe" set "PY=%~dp0..\.venv\Scripts\python.exe"
"%PY%" -m ntests %*
