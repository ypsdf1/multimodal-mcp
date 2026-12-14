#!/usr/bin/env bash
# ============================================================
#  多模态 MCP server 启动脚本（Linux / WSL / macOS，开箱即用版）
#
#  用法:
#    ./start_mcp.sh              前台运行，Ctrl+C 停止
#    ./start_mcp.sh --port 8899  自定义参数透传给 server
#
#  流程（全程用全局 Python，不建虚拟环境）:
#    1. 检测 Python 3（没有则提示安装）
#    2. 检测依赖 mcp/requests/uvicorn（缺了自动 pip 安装）
#       - Ubuntu 24.04+ 全局 pip 受 PEP 668 保护，自动加 --break-system-packages
#       - 默认源失败切清华镜像
#    3. 启动 MCP server
#
#  端点（opencode / workbuddy 的 mcp 配置用这个 URL）:
#    http://127.0.0.1:8899/mcp
# ============================================================

set -u
cd "$(dirname "$0")"

# ---------- 1) 检测 Python 3 ----------
PY=""
for cand in python3 python; do
    if command -v "$cand" >/dev/null 2>&1; then
        if "$cand" -c 'import sys; sys.exit(0 if sys.version_info[0]>=3 else 1)' 2>/dev/null; then
            PY="$cand"
            break
        fi
    fi
done
if [ -z "$PY" ]; then
    echo "[错误] 没有找到 Python 3，请先安装："
    echo "  Debian/Ubuntu/WSL:  sudo apt update && sudo apt install -y python3 python3-pip"
    echo "  macOS:              brew install python3"
    exit 1
fi
echo "[1/3] Python: $($PY --version 2>&1)"

# ---------- 2) 检测/安装依赖（全局环境） ----------
echo "[2/3] 检测依赖（mcp / requests / uvicorn / pypinyin）..."

# pip 本身都没有的情况（如 Ubuntu 裸环境只装了 python3）→ 先自动装 pip
if ! "$PY" -m pip --version >/dev/null 2>&1; then
    echo "      未检测到 pip，尝试自动安装..."
    if command -v apt-get >/dev/null 2>&1; then
        sudo apt-get update -qq && sudo apt-get install -y -qq python3-pip 2>/dev/null
    fi
    if ! "$PY" -m pip --version >/dev/null 2>&1; then
        # apt 装不上就试 ensurepip / get-pip.py
        "$PY" -m ensurepip --upgrade 2>/dev/null
    fi
    if ! "$PY" -m pip --version >/dev/null 2>&1; then
        echo "[错误] pip 安装失败，请手动执行: sudo apt install -y python3-pip"
        exit 1
    fi
    echo "      pip 安装完成: $("$PY" -m pip --version 2>&1 | head -1)"
fi

if "$PY" -c "import mcp, requests, uvicorn, pypinyin" >/dev/null 2>&1; then
    echo "      依赖齐全，跳过安装"
else
    echo "      缺少依赖，自动安装到全局环境..."
    # Ubuntu 24.04+ 全局 pip 受 PEP 668 保护；Debian 预装的包（如 typing_extensions）
    # 没有 RECORD 文件，pip 想升级会报 "Cannot uninstall ... RECORD file not found"。
    # 依次尝试：普通安装 → --break-system-packages → 加 --ignore-installed（跳过卸载冲突）→ 清华镜像兜底
    if ! "$PY" -m pip install --quiet "mcp[cli]" requests uvicorn pypinyin 2>/dev/null; then
        if ! "$PY" -m pip install --quiet --break-system-packages "mcp[cli]" requests uvicorn pypinyin 2>/dev/null; then
            if ! "$PY" -m pip install --quiet --break-system-packages --ignore-installed "mcp[cli]" requests uvicorn pypinyin 2>/dev/null; then
                echo "      默认源失败，切换清华镜像 + ignore-installed 重试..."
                "$PY" -m pip install --quiet --break-system-packages --ignore-installed "mcp[cli]" requests uvicorn pypinyin \
                    -i https://pypi.tuna.tsinghua.edu.cn/simple || {
                    echo "[错误] 依赖安装失败，请检查网络后手动执行："
                    echo "  $PY -m pip install --break-system-packages --ignore-installed 'mcp[cli]' requests uvicorn pypinyin"
                    exit 1
                }
            fi
        fi
    fi
    # 复查
    if ! "$PY" -c "import mcp, requests, uvicorn, pypinyin" >/dev/null 2>&1; then
        echo "[错误] 安装后仍无法导入依赖，请手动排查"
        exit 1
    fi
    echo "      依赖安装完成"
fi

# ---------- 3) 启动 ----------
echo "[3/3] 启动多模态 MCP server..."
echo "端点: http://127.0.0.1:8899/mcp   管理面板: http://127.0.0.1:8899/admin"
echo
exec "$PY" -m multimodal_mcp.server --transport streamable-http --port 8899 "$@"
