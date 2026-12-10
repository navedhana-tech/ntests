@echo off
rem The qa command: the agents CLI, with qa_agents and the vendored browser-use importable; the .venv setup.ps1 makes, if any
setlocal
set "PYTHONPATH=%~dp0;%~dp0vendor;%PYTHONPATH%"
set "PY=python"
if exist "%~dp0..\.venv\Scripts\python.exe" set "PY=%~dp0..\.venv\Scripts\python.exe"
"%PY%" -m qa_agents.cli %*
