@echo off
rem The ntests desktop app, with no console window. Build the screens first: setup.ps1 does, or pnpm --dir apps\desktop build
set "PYTHONPATH=%~dp0;%PYTHONPATH%"
set "PYW=pythonw"
if exist "%~dp0..\.venv\Scripts\pythonw.exe" set "PYW=%~dp0..\.venv\Scripts\pythonw.exe"
start "" "%PYW%" -m ntests.desktop %*
