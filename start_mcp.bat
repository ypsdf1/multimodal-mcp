@echo off
rem ============================================================
rem  Multimodal MCP server launcher (开箱即用版)
rem
rem  Usage:
rem    Double-click this file           -> foreground; close window = stop
rem    Or run in your own terminal:
rem      start_mcp.bat --port 8899
rem
rem  What it does:
rem    1. Find Python 3 (python / py launcher)
rem    2. Check required libs (mcp, requests, uvicorn, pypinyin)
rem    3. Auto pip-install anything missing (with mirrors fallback)
rem    4. Start the MCP server
rem
rem  Endpoint (use this URL in opencode / workbuddy mcp config):
rem      http://127.0.0.1:8899/mcp
rem ============================================================

cd /d "%~dp0"

rem ---------- 1) Find Python 3 ----------
set "PYCMD="
where python >nul 2>nul && call :check_py python && set "PYCMD=python"
if not defined PYCMD (
    where py >nul 2>nul && call :check_py py && set "PYCMD=py"
)
if not defined PYCMD (
    echo [错误] 没有找到 Python 3，请先安装：https://www.python.org/downloads/
    echo 安装时勾选 "Add Python to PATH"
    pause
    exit /b 1
)
goto :deps

:check_py
rem 参数 %1 = python 命令，验证它是 3.x 版本
%~1 -c "import sys; sys.exit(0 if sys.version_info[0]>=3 else 1)" >nul 2>nul
exit /b %errorlevel%

:deps
rem ---------- 2) Check required libs ----------
echo [1/3] 检测运行环境（Python 3 + mcp/requests/uvicorn/pypinyin）...
%PYCMD% -c "import mcp, requests, uvicorn, pypinyin" >nul 2>nul
if %errorlevel%==0 goto :start

rem ---------- 3) Auto-install missing libs ----------
echo [2/3] 缺少依赖，自动安装中...
%PYCMD% -m pip install "mcp[cli]" requests uvicorn pypinyin --quiet
if %errorlevel%==0 goto :verify

echo [重试] 默认源安装失败，切换清华镜像重试...
%PYCMD% -m pip install "mcp[cli]" requests uvicorn pypinyin -i https://pypi.tuna.tsinghua.edu.cn/simple --quiet
if %errorlevel%==0 goto :verify

echo [错误] 依赖安装失败，请检查网络后手动执行：
echo   %PYCMD% -m pip install "mcp[cli]" requests uvicorn pypinyin
pause
exit /b 1

:verify
echo [验证] 复查依赖...
%PYCMD% -c "import mcp, requests, uvicorn, pypinyin" >nul 2>nul
if %errorlevel%==0 goto :start
echo [错误] 安装后仍无法导入依赖，请手动排查
pause
exit /b 1

:start
rem ---------- 4) Start server ----------
echo [3/3] 启动多模态 MCP server...
echo 端点: http://127.0.0.1:8899/mcp   管理面板: http://127.0.0.1:8899/admin
echo.
%PYCMD% -m multimodal_mcp.server --transport streamable-http --port 8899 %*

pause
