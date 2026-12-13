@echo off
rem ============================================================
rem  Multimodal MCP server launcher (run in your own terminal)
rem
rem  Usage:
rem    Double-click this file           -> foreground; close window = stop
rem    Or run in your own terminal:
rem      start_mcp.bat --port 8899
rem
rem  Endpoint (use this URL in opencode / workbuddy mcp config):
rem      http://127.0.0.1:8899/mcp
rem ============================================================

rem Go to script dir (= mcp\ dir) so python -m can find the package
cd /d "%~dp0"

rem Find python: prefer python, fallback to py
set "PYCMD=python"
where python >nul 2>nul || set "PYCMD=py"

%PYCMD% -m multimodal_mcp.server --transport streamable-http --port 8899 %*

pause
