@echo off
rem The ntests command: the backend's command line (python -m ntests), with the ntests package importable
setlocal
set "PYTHONPATH=%~dp0;%PYTHONPATH%"
python -m ntests %*
