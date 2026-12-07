@echo off
rem The ntests desktop app, with no console window. Build the screens first: pnpm --dir apps\desktop build
set "PYTHONPATH=%~dp0;%PYTHONPATH%"
start "" pythonw -m ntests.desktop %*
