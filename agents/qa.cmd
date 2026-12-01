@echo off
rem The qa command: the agents CLI, with qa_agents and the vendored browser-use importable
setlocal
set "PYTHONPATH=%~dp0;%~dp0vendor;%PYTHONPATH%"
python -m qa_agents.cli %*
