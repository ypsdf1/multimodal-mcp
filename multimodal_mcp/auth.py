"""SQLite 认证管理模块。

- MCP 工具 key（sk-xxx OpenAI 标准格式）存 SQLite（路径可用环境变量 MCP_AUTH_DB 覆盖）
- 后台面板 key 不走数据库：直接读服务器上任意 txt 文件的明文比对
  （环境变量 MCP_PANEL_KEY_FILE 或启动参数 --panel-key-file 指定文件；
    不指定则自动找部署目录下第一个 .txt 文件）
- 最多 10 个 MCP key，满了先删最旧的
- 本地回环/内网 IP 免 key，外网强制 key
- 鉴权判定在 ASGI middleware 层做（每个 HTTP 请求都要过，包括 initialize）
"""

from __future__ import annotations

import ipaddress
import os
import secrets
import sqlite3
import time
from pathlib import Path
from urllib.parse import parse_qs

MAX_KEYS = 10


def _db_path() -> Path:
    env = os.environ.get("MCP_AUTH_DB", "").strip()
    if env:
        return Path(env)
    return Path(__file__).resolve().parent / "mcp_auth.db"


_conn: sqlite3.Connection | None = None


def _db() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        p = _db_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        _conn = sqlite3.connect(str(p), check_same_thread=False)
        for table in ("admin_keys", "mcp_keys"):
            _conn.execute(f"""
                CREATE TABLE IF NOT EXISTS {table} (
                    key_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    prefix TEXT NOT NULL,
                    key_hash TEXT NOT NULL,
                    label TEXT DEFAULT '',
                    created_at REAL NOT NULL
                )
            """)
        _conn.commit()
    return _conn


# ---------- 双 key 池（互不相通） ----------
# 面板 key  = 存服务器上任意 txt 文件的明文（MCP_PANEL_KEY_FILE 指定，或自动找第一个 .txt），
#             拼到 url/admin?token=xxx 用，只能开面板，干不了 MCP 活。
# mcp key   = sk-xxx OpenAI 标准格式，存 SQLite，配在 mcp.json 的 Authorization: Bearer，
#             真正给 recognize_image/video/audio 干活。
# 两个 key 互相不通：面板 key 拿去请求 /mcp 一律 401，MCP key 开不了 /admin。
POOL_ADMIN = "admin"
POOL_MCP = "mcp"


def _pool_table(pool: str) -> str:
    return "admin_keys" if pool == POOL_ADMIN else "mcp_keys"


# ---------- 面板 key（txt 文件明文，不走数据库） ----------

def _panel_txt_files() -> list[Path]:
    """面板 key 所在的 txt 文件列表：
    1) 环境变量 MCP_PANEL_KEY_FILE 指定（可逗号分隔多个文件）→ 只用指定的
    2) 没指定 → 部署目录下所有 *.txt 文件都算（任意 txt 里存的面板 key 都能开面板）
    """
    env = os.environ.get("MCP_PANEL_KEY_FILE", "").strip()
    if env:
        out = []
        for part in env.split(","):
            p = Path(part.strip())
            if p.is_file():
                out.append(p)
        if out:
            return out
    # 没指定：部署目录（MCP_AUTH_DB 同目录 / 包上级目录）下所有 .txt
    dirs = []
    try:
        dirs.append(_db_path().parent)
    except Exception:
        pass
    dirs.append(Path(__file__).resolve().parent.parent)  # 包上级目录
    files = []
    seen = set()
    for d in dirs:
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.txt")):
            rp = str(f.resolve())
            if rp not in seen:
                seen.add(rp)
                files.append(f)
    return files


def check_panel_key(token: str) -> bool:
    """校验面板 key：URL 拼的 ?token= 与服务器上任意 txt 文件内容（去空白）逐字比对。
    部署目录下所有 .txt 都是面板 key 文件，任意一个内容对上即放行。"""
    if not token:
        return False
    token = token.strip()
    if not token:
        return False
    for f in _panel_txt_files():
        try:
            content = f.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        # 文件里可能有多行（历史遗留），任一行匹配即放行
        for line in content.splitlines():
            if line.strip() and line.strip() == token:
                return True
    return False


# ---------- 本地/内网判断 ----------

LOCAL_TRUSTED = [
    "127.0.0.0/8",
    "::1/128",
    "10.0.0.0/8",
    "192.168.0.0/16",
    "172.16.0.0/12",
]
_NETWORKS = [ipaddress.ip_network(n) for n in LOCAL_TRUSTED]


def is_local_ip(ip: str | None) -> bool:
    """回环/内网 IP → 免 key；其它（含 None）→ 需 key。"""
    if not ip:
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for net in _NETWORKS:
        if addr in net:
            return True
    return False


def is_private_ip(ip: str | None) -> bool:
    return is_local_ip(ip)


# ---------- key 生成 / 校验 ----------

def generate_key() -> str:
    """生成 sk-xxxx 风格的 key（32 位随机 hex，前缀 sk-）。"""
    return "sk-" + secrets.token_hex(16)


def _hash(key: str) -> str:
    import hashlib
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def check_key(bearer_key: str, pool: str = POOL_MCP) -> bool:
    """校验 key（明文）。pool=admin 时查 admin 池（面板），pool=mcp 时查 mcp 池（工具调用）。
    两池互不相通：admin key 拿去请求 /mcp 一律 401，反之亦然。"""
    if not bearer_key:
        return False
    conn = _db()
    table = _pool_table(pool)
    row = conn.execute(
        f"SELECT 1 FROM {table} WHERE key_hash = ? LIMIT 1",
        (_hash(bearer_key),),
    ).fetchone()
    return row is not None


# ---------- 管理面板（txt） ----------

def add_key(label: str = "", pool: str = POOL_MCP) -> str:
    """新增 key 到指定池。满 MAX_KEYS 时自动删最旧的，返回新 key 明文（仅此刻可拿到）。"""
    key = generate_key()
    conn = _db()
    table = _pool_table(pool)
    count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    if count >= MAX_KEYS:
        # 删最旧的（key_id 最小）
        conn.execute(f"DELETE FROM {table} WHERE key_id = (SELECT MIN(key_id) FROM {table})")
        conn.commit()
    conn.execute(
        f"INSERT INTO {table} (prefix, key_hash, label, created_at) VALUES (?, ?, ?, ?)",
        (key[:8], _hash(key), label, time.time()),
    )
    conn.commit()
    return key


def delete_key(prefix_or_id: str, pool: str = POOL_MCP) -> bool:
    """按 key_id 或 prefix（sk-xxxx 前 8 位）删除指定池里的 key。"""
    conn = _db()
    table = _pool_table(pool)
    if str(prefix_or_id).isdigit():
        row = conn.execute(
            f"DELETE FROM {table} WHERE key_id = ?", (int(prefix_or_id),)
        )
    else:
        row = conn.execute(
            f"DELETE FROM {table} WHERE prefix = ?", (str(prefix_or_id),)
        )
    conn.commit()
    return row.rowcount > 0


def list_keys(pool: str = POOL_MCP) -> list[dict]:
    """列出指定池的 key。

    除了数据库真实 key_id（内部删除用），额外返回 pos = 位置序号（1、2、3…）。
    pos 是「按创建顺序连续编号」，所以删掉中间一把后剩下的会往前补位，
    新建的 key 也会填回空出来的位置号，面板上不会出现 #8、#9 这种跳号。
    """
    conn = _db()
    table = _pool_table(pool)
    rows = conn.execute(
        f"SELECT key_id, prefix, label, created_at FROM {table} ORDER BY key_id"
    ).fetchall()
    return [
        {"pos": i + 1, "key_id": r[0], "prefix": r[1], "label": r[2], "created_at": r[3]}
        for i, r in enumerate(rows)
    ]


# ---------- 模型启停管理（面板配置，写 DB，可撤销还原） ----------
#
# 规则（用户需求）：
#   - 面板里配置「自定义 chat 模型」→ 停用内置模型
#   - 面板里配置「内置模型」→ 停用自定义模型
#   - 两类互斥，同一时刻只有一类在用
#   - 停用前，把被停用那类供应商的「当前状态数据」整段写进 DB（snapshot 表）
#   - 保存成功后可以「撤销」，从 DB 把 snapshot 还原回 models.json
#
# 说明：models.json 的「模型配置」是 dict，JSON 对象本身无序，
#   但 dict 的插入顺序（python json.loads 保序）就是「停用」语义的可靠实现：
#   只保留在用那类的供应商键，被停用那类的整段数据存进 DB snapshot。

MODEL_SNAPSHOT_TABLE = "model_snapshots"


def save_models_snapshot(reason: str, disabled_kind: str) -> dict | None:
    """把 models.json 当前完整内容存进 DB snapshot 表。
    disabled_kind: 'builtin'（这次停用了内置）/ 'custom'（这次停用了自定义）
    返回 snapshot 记录 dict（id/disabled_kind/reason/created_at）。"""
    conn = _db()
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS {MODEL_SNAPSHOT_TABLE} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            disabled_kind TEXT NOT NULL,
            reason TEXT DEFAULT '',
            models_json TEXT NOT NULL,
            created_at REAL NOT NULL
        )
    """)
    conn.commit()
    from .config import MODELS_FILE
    import json as _json
    if MODELS_FILE.exists():
        content = MODELS_FILE.read_text(encoding="utf-8")
    else:
        content = "{}"
    cur = conn.execute(
        f"INSERT INTO {MODEL_SNAPSHOT_TABLE} (disabled_kind, reason, models_json, created_at) VALUES (?, ?, ?, ?)",
        (disabled_kind, reason, content, time.time()),
    )
    conn.commit()
    return {"id": cur.lastrowid, "disabled_kind": disabled_kind, "reason": reason, "created_at": time.time()}


def list_snapshots() -> list[dict]:
    """列出所有 snapshot（按时间倒序），用于面板展示可撤销项。"""
    conn = _db()
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS {MODEL_SNAPSHOT_TABLE} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            disabled_kind TEXT NOT NULL,
            reason TEXT DEFAULT '',
            models_json TEXT NOT NULL,
            created_at REAL NOT NULL
        )
    """)
    rows = conn.execute(
        f"SELECT id, disabled_kind, reason, created_at FROM {MODEL_SNAPSHOT_TABLE} ORDER BY id DESC"
    ).fetchall()
    return [
        {"id": r[0], "disabled_kind": r[1], "reason": r[2], "created_at": r[3]}
        for r in rows
    ]


def restore_snapshot(snap_id: int) -> dict:
    """从 DB snapshot 还原 models.json（撤销停用）。返回 {ok, error?}"""
    conn = _db()
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS {MODEL_SNAPSHOT_TABLE} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            disabled_kind TEXT NOT NULL,
            reason TEXT DEFAULT '',
            models_json TEXT NOT NULL,
            created_at REAL NOT NULL
        )
    """)
    row = conn.execute(
        f"SELECT models_json FROM {MODEL_SNAPSHOT_TABLE} WHERE id = ?", (snap_id,)
    ).fetchone()
    if row is None:
        return {"ok": False, "error": f"snapshot #{snap_id} 不存在"}
    from .config import MODELS_FILE
    import json as _json
    # 先校验还原内容是合法 JSON 再写盘
    try:
        _json.loads(row[0])
    except Exception as e:
        return {"ok": False, "error": f"snapshot 内容损坏，拒绝还原: {e}"}
    MODELS_FILE.write_text(row[0], encoding="utf-8")
    # 清掉该 snapshot（一次还原即用即弃，避免重复还原覆盖新配置）
    conn.execute(f"DELETE FROM {MODEL_SNAPSHOT_TABLE} WHERE id = ?", (snap_id,))
    conn.commit()
    return {"ok": True}


def delete_snapshot(snap_id: int) -> bool:
    """删除指定 snapshot（不还原，只丢弃）。"""
    conn = _db()
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS {MODEL_SNAPSHOT_TABLE} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            disabled_kind TEXT NOT NULL,
            reason TEXT DEFAULT '',
            models_json TEXT NOT NULL,
            created_at REAL NOT NULL
        )
    """)
    cur = conn.execute(f"DELETE FROM {MODEL_SNAPSHOT_TABLE} WHERE id = ?", (snap_id,))
    conn.commit()
    return cur.rowcount > 0


# ---------- ASGI middleware ----------

async def auth_middleware(asgi_app):
    """包裹 streamable_http_app，对每个 HTTP 请求做本地/外网 + Bearer 鉴权。

    MCP 客户端（opencode/workbuddy）通过 mcp.json 的 headers.Authorization 传 key；
    本地 127.0.0.1 调用免 key。
    """
    async def wrapped(scope, receive, send):
        if scope.get("type") != "http":
            # 非 HTTP（websocket 等）直接放行
            await asgi_app(scope, receive, send)
            return

        method = scope.get("method", "").upper()
        client_host = (scope.get("client") or [None])[0]
        # client 是 (ip, port)
        client_ip = client_host if isinstance(client_host, str) else None

        trusted = is_local_ip(client_ip)

        # GET 只取路径（CORS 预检等不需要鉴权），其它方法都鉴权
        if not trusted and method not in ("GET", "OPTIONS"):
            # 找 Authorization header
            headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
            authz = headers.get("authorization", "")
            bearer = authz[7:] if authz.lower().startswith("bearer ") else ""
            if not check_key(bearer):
                async def send_401():
                    body = b'{"error":{"message":"401 Unauthorized: missing or invalid Bearer key"}}'
                    await send({
                        "type": "http.response.start",
                        "status": 401,
                        "headers": [
                            [b"content-type", b"application/json"],
                            [b"content-length", str(len(body)).encode()],
                        ],
                    })
                    await send({"type": "http.response.body", "body": body, "more_body": False})
                await send_401()
                return

        await asgi_app(scope, receive, send)

    return wrapped
