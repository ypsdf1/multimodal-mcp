"""MCP server 入口：多模态识别工具集。

用法：
  远程（streamable-http，opencode remote 推荐）:
      python server.py --transport streamable-http --port 8899
      → url: http://127.0.0.1:8899/mcp
  本地（stdio）:
      python server.py --transport stdio

opencode 接入示例（opencode.json）：
  "mcp": { "servers": {
      "multimodal": {
        "type": "remote",
        "url": "http://127.0.0.1:8899/mcp"
      } } }

工具：
  - recognize_image   图片识别（高精度文字转录 + 画面关键信息）
  - recognize_video   视频识别
  - recognize_audio   音频转录
  - list_multimodal_models  列出可用模型
"""

from __future__ import annotations

import argparse
import sys
import time

from mcp.server import Server
from mcp import types as t

from .config import RESOLVER, disable_provider_kind
from .recognize import recognize
from . import auth
from . import config

server = Server("multimodal-mcp")

MEDIA_SCHEMA = {
    "type": "object",
    "properties": {
        "media": {
            "type": "string",
            "description": "媒体内容。支持：1) 本地文件路径（绝对或相对）；2) http(s) URL；3) data:xxx;base64,... 数据URI",
        },
        "prompt": {"type": "string", "description": "自定义识别指令（可选），不填用默认指令"},
        "model": {"type": "string", "description": "指定识别模型（可选），不填则用 models.json 各供应商的「默认使用」"},
    },
    "required": ["media"],
}


# ---------------- 工具注册 ----------------

def _do_list_models() -> list[t.TextContent]:
    models = RESOLVER.list_models()
    defaults = RESOLVER.default_model_names()
    lines = [
        f"- {m['model']}（{m['provider']}{'，自定义' if m['is_custom'] else '，内置'}，{m['base_url']}）"
        for m in models
    ]
    lines.append(f"默认识别模型队列: {', '.join(defaults) if defaults else '（无）'}")
    return [t.TextContent(type="text", text="\n".join(lines))]


def _do_recognize(name: str, args: dict) -> list[t.TextContent]:
    media_type = name.split("_")[1]  # image / video / audio
    media = (args.get("media") or "").strip()
    if not media:
        return [t.TextContent(type="text", text="错误：缺少 media 参数", isError=True)]
    result = recognize(
        media=media,
        media_type=media_type,
        prompt=args.get("prompt"),
        model=args.get("model"),
    )
    if result["ok"]:
        text = f"[识别成功 | 模型: {result['model']} | 供应商: {result['provider']}]\n\n{result['result']}"
        return [t.TextContent(type="text", text=text)]
    return [t.TextContent(type="text", text=f"[识别失败] {result['error']}", isError=True)]


async def handle_list_tools(params: t.ListToolsRequest) -> t.ListToolsResult:
    return t.ListToolsResult(tools=[
        t.Tool(
            name="recognize_image",
            description=(
                "识别图片内容：图中的文字（高精度转录，优于OCR）+ 画面关键信息"
                "（人物/场景/物品/字幕/图表/公式等）。media 支持本地路径、http(s) URL、base64 data URI。"
                "非多模态模型需要看图/OCR时调用此工具。"
            ),
            inputSchema=MEDIA_SCHEMA,
        ),
        t.Tool(
            name="recognize_video",
            description=(
                "识别视频内容：画面关键信息 + 台词/字幕转录。media 支持本地路径、http(s) URL。"
                "并非所有模型都支持视频输入，失败时可换支持视频的模型（model 参数）重试。"
            ),
            inputSchema=MEDIA_SCHEMA,
        ),
        t.Tool(
            name="recognize_audio",
            description=(
                "识别音频内容：语音逐字转录（保留原文）+ 非语音信息（背景音乐/环境声/情绪）。"
                "media 支持本地路径、http(s) URL、base64 data URI。"
            ),
            inputSchema=MEDIA_SCHEMA,
        ),
        t.Tool(
            name="list_multimodal_models",
            description="列出 models.json 中可用的识别模型（供应商来源、是否自定义、默认模型队列）。",
            inputSchema={"type": "object", "properties": {}},
        ),
    ])


async def handle_call_tool(params: t.CallToolRequestParams) -> t.CallToolResult:
    args = params.arguments or {}
    name = params.name
    if name == "list_multimodal_models":
        return t.CallToolResult(content=_do_list_models())
    if name in ("recognize_image", "recognize_video", "recognize_audio"):
        return t.CallToolResult(content=_do_recognize(name, args))
    return t.CallToolResult(content=[t.TextContent(type="text", text=f"未知工具: {name}", isError=True)])


# MCP lowlevel API 注册（公开 API）：
#   add_request_handler(method, params_type, handler)
#   params_type 必须是 RequestParams 子类（校验请求 params 的 schema）
#   handler 签名为 async fn(ctx, typed_params)，返回对应 Result 对象
server.add_request_handler("tools/list", t.ListToolsRequest, lambda ctx, params: handle_list_tools(params))
server.add_request_handler("tools/call", t.CallToolRequestParams, lambda ctx, params: handle_call_tool(params))


# ---------------- 运行入口 ----------------

def main():
    parser = argparse.ArgumentParser(description="多模态识别 MCP server")
    parser.add_argument("--transport", choices=["stdio", "streamable-http", "sse"], default="streamable-http")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8899)
    parser.add_argument("--mcp-path", default="/mcp", help="streamable-http 的 URL 路径")
    parser.add_argument("--public-ip", default="", help="部署服务器时填公网 IP，加入 Host 白名单")
    args = parser.parse_args()

    if args.transport == "stdio":
        import anyio
        from mcp.server.stdio import stdio_server

        async def run_stdio():
            async with stdio_server() as (read_stream, write_stream):
                await server.run(
                    read_stream,
                    write_stream,
                    server.create_initialization_options(),
                )

        anyio.run(run_stdio)
        return

    if args.transport == "sse":
        # 旧式 SSE（/sse + /messages），兼容旧客户端
        from mcp.server.sse import SseServerTransport
        from starlette.applications import Starlette
        from starlette.requests import Request
        from starlette.responses import Response
        from starlette.routing import Route

        sse = SseServerTransport("/messages/")

        async def sse_endpoint(request: Request):
            async with sse.connect_sse(request.scope, request.receive, request._send) as (read_stream, write_stream):
                await server.run(
                    read_stream,
                    write_stream,
                    server.create_initialization_options(),
                )
            return Response()

        app = Starlette(routes=[Route("/sse", endpoint=sse_endpoint)])
        import uvicorn

        print(f"[multimodal-mcp] SSE 端点: http://{args.host}:{args.port}/sse", file=sys.stderr)
        uvicorn.run(app, host=args.host, port=args.port, log_level="info")
        return

    # ---- streamable-http（默认，opencode remote 推荐） ----
    # 鉴权逻辑（本地/内网免 key，外网强制 Bearer key）
    # 管理面板：/admin 是 Web UI（浏览器点按钮管理 key）；/api/keys 是 JSON API（程序调用）
    from starlette.responses import HTMLResponse, JSONResponse, Response
    from starlette.requests import Request
    import json as _json

    # ---------- Web UI 面板 ----------
    ADMIN_HTML = """<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>多模态 MCP - key 管理</title>
<style>
  body{font-family:-apple-system,'Microsoft YaHei',sans-serif;margin:24px auto;background:#f7f8fa;color:#222;max-width:1100px;padding:0 24px}
  h1{font-size:20px}
  .card{background:#fff;border:1px solid #e5e7eb;border-radius:8px;padding:20px;margin:14px 0}
  .card > b{display:block;margin-bottom:10px;font-size:15px}
  table{width:100%;border-collapse:collapse;margin-top:8px}
  th,td{padding:8px;border-bottom:1px solid #eee;text-align:left;font-size:13px}
  th{background:#fafafa}
  .btn{cursor:pointer;border:1px solid #d1d5db;border-radius:6px;padding:7px 14px;background:#fff;font-size:13px}
  .btn:hover{background:#f0f0f0}
  .btn-primary{background:#2563eb;color:#fff;border-color:#2563eb}
  .btn-primary:hover{background:#1d4ed8}
  .btn-danger{background:#dc2626;color:#fff;border-color:#dc2626}
  .newkey{font-family:monospace;background:#111827;color:#4ade80;padding:10px;border-radius:6px;word-break:break-all;margin-top:8px;font-size:13px}
  .empty{color:#888;font-size:13px}
  .hint{font-size:12px;color:#888;margin-top:4px;line-height:1.6}
  .badge{display:inline-block;background:#e0e7ff;color:#3730a3;border-radius:10px;padding:2px 8px;font-size:12px}
  /* 表单：标签一行、控件一行，统一宽度 */
  .form-row{margin:14px 0}
  .form-row label{display:block;font-size:13px;color:#374151;margin-bottom:5px;font-weight:600}
  .form-row .sub{font-weight:400;color:#9ca3af;font-size:12px}
  .form-row input[type=text],.form-row textarea,.form-row select{
    display:block;width:100%;box-sizing:border-box;padding:8px 10px;
    border:1px solid #d1d5db;border-radius:6px;font-size:13px;font-family:inherit;background:#fff}
  .form-row input:focus,.form-row textarea:focus,.form-row select:focus{outline:none;border-color:#2563eb}
  .form-row textarea{resize:vertical}
  .btn-row{margin-top:14px}
  .btn-row .btn{margin-right:8px}
</style>
</head>
<body>
<h1>多模态 MCP · key 管理</h1>
<div class="card">
  <b>MCP 工具 key</b>
  <div class="hint" style="margin:0 0 8px">sk-xxx OpenAI 标准格式，配在 mcp.json 的 Authorization: Bearer，真正给识别工具干活 <span class="badge" id="cnt-mcp"></span></div>
  <div class="btn-row"><button class="btn btn-primary" onclick="addKey()">＋ 新建 MCP key</button></div>
  <div class="hint">满 10 个自动删最旧的。新建后把明文复制存好，配到 mcp.json 里</div>
  <div id="newkey-mcp"></div>
  <table><thead><tr><th>#</th><th>前缀</th><th>备注</th><th>创建时间</th><th>操作</th></tr></thead>
  <tbody id="tbody-mcp"></tbody></table>
</div>
<div class="card">
  <b>后台面板 key</b>
  <div class="hint">仅用于打开本面板，与 MCP key 不是同一把。面板 key 不存数据库，直接读服务器上任意 txt 文件的明文比对。</div>
  <div class="hint">要换面板 key：编辑服务器上的 txt 文件（如 001.txt）内容即可，浏览器访问时拼到 url/admin?token=文件内容。</div>
</div>
<div class="card">
  <b>当前模型</b>
  <div class="hint" style="margin:0 0 8px">各供应商 + 可用模型 + 默认使用；「生效中」徽标是当前实际发起识别请求的模型</div>
  <div id="current-models">加载中…</div>
</div>
<div class="card">
  <b>添加自定义模型</b>
  <div class="hint" style="margin:0 0 6px">填厂家给的 baseurl / apikey / 模型列表，保存后立即生效</div>
  <div class="form-row">
    <label>baseurl <span class="sub">厂家地址，如 https://example.com/v1</span></label>
    <input type="text" id="c-baseurl" placeholder="https://example.com/v1">
  </div>
  <div class="form-row">
    <label>apikey <span class="sub">厂家开放平台的 key，如 sk-xxx</span></label>
    <input type="text" id="c-apikey" placeholder="sk-xxx">
  </div>
  <div class="form-row">
    <label>max_token <span class="sub">上下文长度，可空（默认 20 万）</span></label>
    <input type="text" id="c-maxtoken" placeholder="可空">
  </div>
  <div class="form-row">
    <label>可用模型 <span class="sub">一行一个；可点上面「拉取模型」自动填充</span></label>
    <textarea id="c-models" rows="4" placeholder="model-1&#10;model-2"></textarea>
  </div>
  <div class="form-row">
    <label>拉取模型 <span class="sub">用上面填的 baseurl + apikey 打 /models 接口，把模型列表一键填进来</span></label>
    <button class="btn" onclick="fetchModels()">拉取模型</button>
    <div id="fetch-msg" class="newkey" style="display:none"></div>
  </div>
  <div class="form-row">
    <label>默认使用 <span class="sub">从上面模型里选，可空默认第一个</span></label>
    <select id="c-default"></select>
  </div>
  <div class="btn-row"><button class="btn btn-primary" onclick="addCustomModel(false)">保存自定义模型</button></div>
  <div id="custom-msg" class="newkey" style="display:none"></div>
</div>
<div class="card">
  <b>切换供应商 / 默认模型</b>
  <div class="hint" style="margin:0 0 8px">下拉列出 供应商.json 全部供应商（当前在用的置顶，其余按字母排序）。选当前供应商→直接换默认模型；切换到别的供应商→要输 apikey 验证连通性后自动切换（模型列表自动拉取）</div>
  <div class="form-row">
    <label>供应商 <span class="sub" id="provider-count"></span></label>
    <select id="b-supplier"></select>
  </div>
  <div class="hint" id="supplier-hint"></div>
  <div class="form-row" id="apikey-row" style="display:none">
    <label>apikey <span class="sub">切换到这个供应商必填，验证连通性用</span></label>
    <input type="text" id="b-apikey" placeholder="sk-xxx 或该厂家给的 key">
  </div>
  <div class="form-row" id="models-row">
    <label>可用模型 <span class="sub">当前供应商的模型（可编辑）；切换新供应商时自动拉取不用填</span></label>
    <textarea id="b-models" rows="3" placeholder="选择供应商后自动填充"></textarea>
    <button class="btn" style="margin-top:6px" onclick="fetchSwitchModels()">拉取模型</button>
  </div>
  <div class="form-row">
    <label>默认模型 <span class="sub">从上面可用模型里选</span></label>
    <select id="b-model"></select>
  </div>
  <div class="btn-row"><button class="btn btn-primary" onclick="setDefaultModel()">应用</button></div>
  <div id="builtin-msg" class="newkey" style="display:none"></div>
</div>
<div class="card">
  <b>模型启停（自定义 / 内置互斥）</b>
  <div class="hint" style="margin:0 0 8px">配了自定义就停用内置，配了内置就停用自定义；停用前自动存快照，可随时撤销还原</div>
  <div id="model-status">加载中…</div>
  <div class="btn-row" style="margin-top:10px">
    <button class="btn btn-primary" onclick="disableModels('builtin')">停用内置模型（保留自定义）</button>
    <button class="btn btn-primary" onclick="disableModels('custom')">停用自定义模型（保留内置）</button>
  </div>
  <div id="model-msg" class="newkey" style="display:none"></div>
  <table style="margin-top:8px"><thead><tr><th>快照#</th><th>停用了</th><th>备注</th><th>时间</th><th>操作</th></tr></thead>
  <tbody id="tbody-snap"></tbody></table>
  <div class="empty" id="empty-snap" style="display:none">暂无可撤销的快照</div>
</div>
<script>
// 记住 URL 里的 ?token=（外网用 token 开面板，后续所有 API 调用都要带上它）
const TOKEN = new URLSearchParams(location.search).get('token') || '';
function apiPath(p){
  // 把 token 拼到任意 /api/... 路径上（无 token 时原样返回，本地/内网免 key）
  if(!TOKEN) return p;
  return p + (p.includes('?') ? '&' : '?') + 'token=' + encodeURIComponent(TOKEN);
}
// 统一错误提取：后端 401 返回 {"error":{"message":"..."}}，要取 .message 显示
function errMsg(d){
  if(d && d.error){
    if(typeof d.error === 'string') return d.error;
    return d.error.message || JSON.stringify(d.error);
  }
  return '未知错误';
}
// 时间戳 → 本地时区（北京时间 UTC+8）的 "YYYY-MM-DD HH:MM" 显示。
// 不能用 toISOString()——那是 UTC+0 世界时间，会显示成差 8 小时的假时间。
function fmtTime(ts){
  const d = new Date(ts * 1000);
  const p = n => String(n).padStart(2, '0');
  return d.getFullYear() + '-' + p(d.getMonth()+1) + '-' + p(d.getDate())
       + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
}
async function load(){
  const r = await fetch(apiPath('/api/admin/keys')); const d = await r.json();
  if(!d.ok){ alert('加载 key 列表失败: ' + errMsg(d)); return; }
  renderMcp(d.mcp);
}
function renderMcp(keys){
  document.getElementById('cnt-mcp').textContent = keys.length + ' / 10';
  const tb = document.getElementById('tbody-mcp'); tb.innerHTML='';
  // # 列用后端给的 pos（位置序号 1、2、3…连续编号）：删掉中间一把后剩下的自动往前补位，
  // 新建的 key 也会填回空出来的位置号，不会出现 #8、#9 这种跳号。
  // 删除按钮仍传真实 key_id（数据库内部主键），功能不受影响。
  keys.forEach(k => {
    const tr=document.createElement('tr');
    tr.innerHTML = `<td>${k.pos}</td><td><code>${k.prefix}</code></td><td>${k.label||'-'}</td><td>${fmtTime(k.created_at)}</td>
      <td><button class="btn btn-danger" onclick="delKey(${k.key_id},'${k.prefix}')">删除</button></td>`;
    tb.appendChild(tr);
  });
}
async function addKey(){
  const label = prompt('MCP key 备注（可选）','') ?? '';
  const r = await fetch(apiPath('/api/admin/keys/add?label='+encodeURIComponent(label)), {method:'POST'});
  const d = await r.json();
  const box = document.getElementById('newkey-mcp');
  if(d.ok){
    box.innerHTML = `★ 新 MCP key：<div class="newkey">${d.key}</div>明文只显示这一次，请立即复制保存，配到 mcp.json 的 Bearer 里。`;
  } else { box.textContent = '创建失败: ' + errMsg(d); }
  load();
}
async function delKey(id,prefix){
  if(!confirm('删除 MCP key #'+id+' ('+prefix+') ？')) return;
  const r = await fetch(apiPath('/api/admin/keys/delete?id='+id), {method:'POST'});
  const d = await r.json();
  if(!d.ok) alert('删除失败: ' + errMsg(d));
  load();
}

// ---------- 模型配置 ----------

// 当前模型数据缓存（供切换内置默认模型的下拉联动）
let CURRENT_MODELS = { providers: [], active_default: [] };

async function loadCurrentModels(){
  const r = await fetch(apiPath('/api/admin/models/current')); const d = await r.json();
  const box = document.getElementById('current-models');
  if(!d.ok){ box.textContent = '加载失败: ' + errMsg(d); return; }
  CURRENT_MODELS = d;
  const active = new Set(d.active_default || []);
  let html = '<table><thead><tr><th>供应商</th><th>类型</th><th>baseurl / 供应商名字</th><th>可用模型</th><th>默认使用</th><th>状态</th></tr></thead><tbody>';
  for(const p of d.providers){
    const isActive = (p.default_model && active.has(p.default_model));
    const typeTag = p.is_custom ? '自定义' : '内置';
    const addr = p.is_custom ? p.baseurl : p.provider_name;
    html += `<tr><td>${p.supplier}</td><td>${typeTag}</td><td>${addr||'-'}</td><td>${(p.models||[]).join('、')||'-'}</td><td>${p.default_model||'-'}</td><td>${isActive?'<span class="badge">生效中</span>':'-'}</td></tr>`;
  }
  html += '</tbody></table>';
  box.innerHTML = html;
  // 联动：供应商下拉（全部供应商置顶当前）+ 默认使用下拉
  fillSupplierSelect();
  fillCustomDefaultOptions();
}

// 当前生效的供应商键名（用于判断「供应商有没有变」）
let ACTIVE_SUPPLIER = '';
// 供应商.json 全部供应商列表（缓存，切换下拉用）
let ALL_PROVIDERS = [];

async function loadAllProviders(){
  const r = await fetch(apiPath('/api/admin/models/all-providers'));
  const d = await r.json();
  if(!d.ok){ ALL_PROVIDERS = []; return; }
  ALL_PROVIDERS = d.providers || [];
  fillSupplierSelect();
}

function fillSupplierSelect(){
  const sel = document.getElementById('b-supplier');
  const prev = sel.value;
  const cnt = document.getElementById('provider-count');

  // 当前 models.json 里已配置的供应商（内置+自定义），用于置顶 + 判断"供应商变没变"
  const activeSet = new Set(CURRENT_MODELS.active_default || []);
  const configured = CURRENT_MODELS.providers || [];
  // 当前生效的「供应商名字」路径集合（内置供应商按 provider_name 匹配 供应商.json 路径）
  const activePaths = new Set(configured.filter(p => !p.is_custom && p.provider_name).map(p => p.provider_name));
  // 自定义供应商的 baseurl 集合（也置顶显示）
  const customBaseUrls = new Set(configured.filter(p => p.is_custom && p.baseurl).map(p => p.baseurl));

  // 1) 先放当前已配置的（置顶，标★生效中）
  let html = '';
  for(const p of configured){
    if(p.is_custom){
      html += `<option value="__custom__${p.supplier}" data-kind="custom" data-key="${p.supplier}">★ ${p.supplier}（自定义·生效中）</option>`;
    } else {
      html += `<option value="${p.provider_name}" data-kind="path" data-key="${p.supplier}">★ ${p.provider_name}（当前生效）</option>`;
    }
  }
  // 2) 再放 供应商.json 全部供应商，按字母排序（排除已置顶的）
  const usedPaths = new Set(configured.filter(p => !p.is_custom).map(p => p.provider_name));
  const rest = ALL_PROVIDERS.filter(p => !usedPaths.has(p.path));
  for(const p of rest){
    html += `<option value="${p.path}" data-kind="path" data-key="">${p.path}</option>`;
  }
  sel.innerHTML = html || '<option value="">（无供应商）</option>';
  if(cnt) cnt.textContent = `共 ${configured.length + rest.length} 个`;

  // 保持之前选中的
  if(prev && [...sel.options].some(o => o.value === prev)) sel.value = prev;
  else if(configured.length) sel.value = [...sel.options][0].value;  // 默认选置顶第一个

  // 记录当前生效供应商（models.json 里的键名）
  const firstActive = configured.find(p => activeSet.has(p.default_model));
  ACTIVE_SUPPLIER = firstActive ? firstActive.supplier : (configured[0] ? configured[0].supplier : '');
  fillBuiltinModels();
}

function currentSelection(){
  // 返回当前下拉选中项的 {kind, pathOrKey}
  const sel = document.getElementById('b-supplier');
  const opt = sel.options[sel.selectedIndex];
  if(!opt) return null;
  const val = opt.value;
  if(val.startsWith('__custom__')) return { kind: 'custom', key: val.slice('__custom__'.length) };
  return { kind: 'path', path: val };
}

function fillBuiltinModels(){
  const sel2 = document.getElementById('b-model');
  const taModels = document.getElementById('b-models');
  const sel = currentSelection();
  if(!sel){ sel2.innerHTML = '<option value="">（无）</option>'; return; }

  let models = [];
  let isCurrent = false;
  if(sel.kind === 'custom'){
    // 当前配置的自定义供应商
    const p = CURRENT_MODELS.providers.find(x => x.supplier === sel.key);
    if(p){ models = p.models || []; isCurrent = true; }
  } else {
    // 按供应商路径找 models.json 里的配置
    const p = CURRENT_MODELS.providers.find(x => !x.is_custom && x.provider_name === sel.path);
    if(p){ models = p.models || []; isCurrent = true; }
  }
  if(taModels) taModels.value = models.join('\\n');
  renderModelOptions(models, isCurrent);
  updateSupplierHint();
}

function renderModelOptions(models, isCurrent){
  const sel2 = document.getElementById('b-model');
  if(!models.length){
    sel2.innerHTML = '<option value="">（该供应商还没配模型，切换后会自动拉取）</option>';
    return;
  }
  // 当前供应商的默认模型高亮选中
  let defModel = '';
  if(isCurrent){
    const p = CURRENT_MODELS.providers.find(x => (CURRENT_MODELS.active_default||[]).includes(x.default_model));
    if(p) defModel = p.default_model;
  }
  sel2.innerHTML = models.map(m => `<option value="${m}" ${m===defModel?'selected':''}>${m}</option>`).join('');
}

function updateSupplierHint(){
  const sel = currentSelection();
  const hint = document.getElementById('supplier-hint');
  if(!hint) return;
  if(!sel){ hint.textContent = ''; return; }
  const activePaths = new Set((CURRENT_MODELS.providers||[]).filter(p => !p.is_custom).map(p => p.provider_name));
  const isCurrent = (sel.kind === 'custom')
    ? (CURRENT_MODELS.providers||[]).some(p => p.is_custom && p.supplier === sel.key && p.baseurl)
    : activePaths.has(sel.path);
  if(isCurrent){
    hint.textContent = '当前就在用这个供应商，直接选模型点「应用」即可。';
    hint.style.color = '#059669';
  } else {
    hint.textContent = '要切换到这个供应商，请先输入它的 apikey 验证连通性（验证通过后自动切换并拉取模型）。';
    hint.style.color = '#d97706';
  }
}

function fillCustomDefaultOptions(){
  // 自定义表单的「默认使用」下拉：跟可用模型 textarea 联动
  // 注意：这里的 split 参数是反斜杠+n 两个字符（JS 换行转义），Python 三引号里必须写双反斜杠
  const ta = document.getElementById('c-models');
  const sel = document.getElementById('c-default');
  const models = ta.value.split('\\n').map(s => s.trim()).filter(Boolean);
  const cur = sel.value;
  sel.innerHTML = '<option value="">（默认第一个）</option>' + models.map(m => `<option value="${m}" ${m===cur?'selected':''}>${m}</option>`).join('');
}

async function fetchModels(){
  const baseurl = document.getElementById('c-baseurl').value.trim();
  const apikey = document.getElementById('c-apikey').value.trim();
  const box = document.getElementById('fetch-msg');
  box.style.display = 'block';
  if(!baseurl || !apikey){
    box.style.background = '#7f1d1d';
    box.textContent = '请先填写 baseurl 和 apikey';
    return;
  }
  box.style.background = '#111827';
  box.style.color = '#9ca3af';
  box.textContent = '拉取中…';
  const params = new URLSearchParams({ baseurl, apikey });
  const r = await fetch(apiPath('/api/admin/models/fetch?' + params.toString()));
  const d = await r.json();
  box.style.color = '#4ade80';
  if(d.ok){
    box.style.background = '#064e3b';
    box.textContent = `拉取成功，共 ${d.models.length} 个模型，已填入下方「可用模型」`;
    // 一键填入可用模型文本域，并刷新「默认使用」下拉
    document.getElementById('c-models').value = d.models.join('\\n');
    fillCustomDefaultOptions();
  } else {
    box.style.background = '#7f1d1d';
    box.textContent = '拉取失败: ' + errMsg(d);
  }
}

async function addCustomModel(force){
  const baseurl = document.getElementById('c-baseurl').value.trim();
  const apikey = document.getElementById('c-apikey').value.trim();
  const maxtoken = document.getElementById('c-maxtoken').value.trim();
  const models = document.getElementById('c-models').value.trim();
  const default_model = document.getElementById('c-default').value;
  const box = document.getElementById('custom-msg');
  if(!baseurl || !apikey || !models){ box.style.display='block'; box.style.background='#7f1d1d'; box.textContent='baseurl / apikey / 可用模型 都不能为空'; return; }

  // 保存前先连通性验证：给厂家打一发"你好"
  box.style.display='block'; box.style.background='#111827'; box.style.color='#9ca3af';
  box.textContent = force ? '强制保存中…' : '正在验证连接（给厂家打一发"你好"）…';

  const params = new URLSearchParams({ baseurl, apikey, max_token: maxtoken, models, default_model });
  if(force) params.set('force', '1');
  const r = await fetch(apiPath('/api/admin/models/add-custom?' + params.toString()), {method:'POST'});
  const d = await r.json();
  box.style.color = '#4ade80';
  if(d.ok){
    box.style.background='#064e3b';
    box.textContent='自定义模型保存成功（连接验证通过），已写入 models.json 并生效。';
    loadCurrentModels();
  } else if(d.need_confirm){
    // 验证失败：弹窗提示"可能信息错了"，让用户选强制保存还是重新填写
    box.style.background='#7f1d1d';
    box.textContent='验证未通过：' + errMsg(d);
    if(confirm('连接验证失败，可能 baseurl / apikey / 模型名 填错了。\\n\\n错误信息：' + errMsg(d) + '\\n\\n点「确定」强制保存（跳过验证），点「取消」返回重新填写信息。')){
      await addCustomModel(true);  // 用户选强制保存，带 force=1 重新提交
    }
  } else {
    box.style.background='#7f1d1d';
    box.textContent='保存失败: ' + errMsg(d);
  }
}

async function setDefaultModel(){
  const sel = currentSelection();
  const model = document.getElementById('b-model').value;
  const modelsTa = document.getElementById('b-models').value.trim();
  const box = document.getElementById('builtin-msg');
  if(!sel){ box.style.display='block'; box.style.background='#7f1d1d'; box.textContent='请选择供应商'; return; }
  if(!model){ box.style.display='block'; box.style.background='#7f1d1d'; box.textContent='请选择默认模型（切换新供应商会先自动拉取模型）'; return; }

  box.style.display='block';
  const apikey = document.getElementById('b-apikey').value.trim();

  // 判断是不是切换到「新供应商」（不在当前 models.json 已配置列表里）
  const activePaths = new Set((CURRENT_MODELS.providers||[]).filter(p => !p.is_custom).map(p => p.provider_name));
  const isConfigured = (sel.kind === 'custom')
    ? (CURRENT_MODELS.providers||[]).some(p => p.is_custom && p.supplier === sel.key && p.baseurl)
    : activePaths.has(sel.path);

  if(!isConfigured){
    // ===== 切换到新供应商：必须输 apikey 验证连通性 =====
    if(!apikey){
      box.style.background='#7f1d1d';
      box.textContent='切换到新供应商必须先填 apikey（用于连通性验证）';
      document.getElementById('apikey-row').style.display='block';
      document.getElementById('b-apikey').focus();
      return;
    }
    box.style.background='#111827'; box.style.color='#9ca3af';
    box.textContent='正在验证新供应商连通性（打一发"你好"）…';
    const vParams = new URLSearchParams({ path: sel.path, apikey });
    const vr = await fetch(apiPath('/api/admin/models/verify-path?' + vParams.toString()));
    const vd = await vr.json();
    if(!vd.ok){
      box.style.color='#4ade80';
      box.style.background='#7f1d1d';
      box.textContent='验证未通过，切换取消：' + errMsg(vd);
      return;
    }
    box.style.background='#064e3b';
    box.textContent='验证通过，正在切换并拉取模型…';
    // 调 switch 接口写入 models.json（模型列表自动拉取；textarea 里编辑过的优先）
    const sParams = new URLSearchParams({ path: sel.path, apikey });
    if(modelsTa) sParams.set('models', modelsTa);
    const sr = await fetch(apiPath('/api/admin/models/switch?' + sParams.toString()), {method:'POST'});
    const sd = await sr.json();
    box.style.color='#4ade80';
    if(sd.ok){
      box.style.background='#064e3b';
      box.textContent=`已切换到「${sel.path}」，${sd.note || ('拉取到 ' + (sd.models||[]).length + ' 个模型')}。`;
      document.getElementById('b-apikey').value = '';
      await loadCurrentModels();
      await loadAllProviders();
      // 切换后把默认模型设为用户选的
      if(model){
        const pParams = new URLSearchParams({ supplier: sd.supplier_key, model });
        const pr = await fetch(apiPath('/api/admin/models/set-default?' + pParams.toString()), {method:'POST'});
        const pd = await pr.json();
        if(pd.ok){
          box.textContent=`已切换到「${sel.path}」，默认模型 ${model}，立即生效。`;
          await loadCurrentModels();
        }
      }
    } else {
      box.style.background='#7f1d1d';
      box.textContent='切换失败: ' + errMsg(sd);
    }
    return;
  }

  // ===== 当前已配置的供应商：只换默认模型 =====
  box.style.background='#111827'; box.style.color='#9ca3af';
  box.textContent='正在应用…';
  const supplierKey = (sel.kind === 'custom') ? sel.key : (CURRENT_MODELS.providers.find(p => !p.is_custom && p.provider_name === sel.path) || {}).supplier;
  if(!supplierKey){ box.style.background='#7f1d1d'; box.textContent='找不到该供应商的配置'; return; }
  const params = new URLSearchParams({ supplier: supplierKey, model });
  const r = await fetch(apiPath('/api/admin/models/set-default?' + params.toString()), {method:'POST'});
  const d = await r.json();
  box.style.color='#4ade80';
  if(d.ok){
    box.style.background='#064e3b';
    box.textContent=`已把「${supplierKey}」的默认模型切换为 ${model}，立即生效。`;
    await loadCurrentModels();
  } else {
    box.style.background='#7f1d1d';
    box.textContent='切换失败: ' + errMsg(d);
  }
}

async function fetchSwitchModels(){
  // 「切换供应商」卡片里的拉取模型按钮：
  //   当前已配置的供应商 → 直接用 models.json 里已存的 key 拉，不用填
  //   切换到新供应商 → 要填 apikey 才能拉
  const sel = currentSelection();
  const apikey = document.getElementById('b-apikey').value.trim();
  const ta = document.getElementById('b-models');
  const box = document.getElementById('builtin-msg');
  if(!sel){ box.style.display='block'; box.style.background='#7f1d1d'; box.textContent='请先选择供应商'; return; }

  // 判断选中的供应商是否已在 models.json 里配置过
  const activePaths = new Set((CURRENT_MODELS.providers||[]).filter(p => !p.is_custom).map(p => p.provider_name));
  let supplierKey = '';
  if(sel.kind === 'custom'){
    const p = (CURRENT_MODELS.providers||[]).find(x => x.is_custom && x.supplier === sel.key && x.baseurl);
    if(p) supplierKey = p.supplier;
  } else {
    const p = (CURRENT_MODELS.providers||[]).find(x => !x.is_custom && x.provider_name === sel.path);
    if(p) supplierKey = p.supplier;
  }

  box.style.display='block';
  if(supplierKey){
    // 已配置的供应商：用已存 key 拉，不需要填
    box.style.background='#111827'; box.style.color='#9ca3af';
    box.textContent='拉取中…（用已配置的 key）';
    const r = await fetch(apiPath('/api/admin/models/refresh?supplier=' + encodeURIComponent(supplierKey)));
    const d = await r.json();
    box.style.color='#4ade80';
    if(d.ok){
      box.style.background='#064e3b';
      box.textContent=`拉取成功，共 ${d.models.length} 个模型，已填入下方。`;
      ta.value = d.models.join('\\n');
      renderModelOptions(d.models, true);
    } else {
      box.style.background='#7f1d1d';
      box.textContent='拉取失败: ' + errMsg(d);
    }
    return;
  }

  // 新供应商（还没配置过）：必须填 apikey
  if(sel.kind !== 'path'){ box.style.display='block'; box.style.background='#7f1d1d'; box.textContent='这个供应商还没配置过，请先在下方填 apikey 再拉取'; return; }
  if(!apikey){ box.style.display='block'; box.style.background='#7f1d1d'; box.textContent='切换到新供应商要先填 apikey 才能拉取模型'; document.getElementById('apikey-row').style.display='block'; document.getElementById('b-apikey').focus(); return; }
  box.style.background='#111827'; box.style.color='#9ca3af';
  box.textContent='拉取中…（新供应商，用刚填的 key）';
  const r = await fetch(apiPath('/api/admin/models/verify-path?path=' + encodeURIComponent(sel.path) + '&apikey=' + encodeURIComponent(apikey)));
  const vd = await r.json();
  if(!vd.ok){
    box.style.background='#7f1d1d';
    box.textContent='验证失败，请检查 apikey：' + errMsg(vd);
    return;
  }
  // 验证通过后用 /fetch 拉模型（verify-path 只验证连通，这里要模型列表）
  const r2 = await fetch(apiPath('/api/admin/models/fetch?path=' + encodeURIComponent(sel.path) + '&apikey=' + encodeURIComponent(apikey)));
  const d = await r2.json();
  box.style.color='#4ade80';
  if(d.ok){
    box.style.background='#064e3b';
    box.textContent=`拉取成功，共 ${d.models.length} 个模型，已填入下方。`;
    ta.value = d.models.join('\\n');
    renderModelOptions(d.models, false);
  } else {
    box.style.background='#7f1d1d';
    box.textContent='拉取失败: ' + errMsg(d);
  }
}

async function loadModels(){
  const r = await fetch(apiPath('/api/admin/models')); const d = await r.json();
  const box = document.getElementById('model-status');
  if(!d.ok){ box.textContent = '加载失败: ' + errMsg(d); return; }
  const custom = (d.custom||[]).length ? d.custom.join('、') : '（无）';
  const builtin = (d.builtin||[]).length ? d.builtin.join('、') : '（无）';
  box.innerHTML = '自定义供应商: <b>'+custom+'</b> ｜ 内置供应商: <b>'+builtin+'</b>';
  renderSnapshots(d.snapshots||[]);
}
function renderSnapshots(snaps){
  const tb = document.getElementById('tbody-snap'); tb.innerHTML='';
  document.getElementById('empty-snap').style.display = snaps.length?'none':'block';
  for(const s of snaps){
    const tr=document.createElement('tr');
    const d=new Date(s.created_at*1000);
    const kind = s.disabled_kind==='builtin'?'内置':'自定义';
    tr.innerHTML = `<td>${s.id}</td><td>${kind}</td><td>${s.reason||'-'}</td><td>${fmtTime(s.created_at)}</td>
      <td><button class="btn" onclick="restoreSnap(${s.id})">撤销还原</button>
          <button class="btn btn-danger" onclick="delSnap(${s.id})">丢弃</button></td>`;
    tb.appendChild(tr);
  }
}
function showModelMsg(text, ok){
  const box = document.getElementById('model-msg');
  box.style.display='block';
  box.style.background = ok?'#064e3b':'#7f1d1d';
  box.textContent = text;
}
async function disableModels(kind){
  const label = kind==='builtin'?'内置':'自定义';
  if(!confirm('确认停用'+label+'模型？停用前会把当前状态写进数据库快照，可撤销还原。')) return;
  const r = await fetch(apiPath('/api/admin/models/disable?kind='+kind), {method:'POST'});
  const d = await r.json();
  if(d.ok){
    showModelMsg('已停用'+label+'模型，停用供应商: '+(d.disabled||[]).join('、')+'。当前状态已存快照 #'+(d.snapshot?d.snapshot.id:'?')+'，可随时撤销还原。', true);
    loadModels();
  } else { showModelMsg('停用失败: '+errMsg(d), false); }
}
async function restoreSnap(id){
  if(!confirm('从快照 #'+id+' 还原 models.json？这会撤销停用，恢复被停用的供应商配置。')) return;
  const r = await fetch(apiPath('/api/admin/models/restore?id='+id), {method:'POST'});
  const d = await r.json();
  if(d.ok){ showModelMsg('已从快照 #'+id+' 还原成功。', true); loadModels(); }
  else { showModelMsg('还原失败: '+errMsg(d), false); }
}
async function delSnap(id){
  if(!confirm('丢弃快照 #'+id+'？（只删除快照，不还原）')) return;
  const r = await fetch(apiPath('/api/admin/models/del-snap?id='+id), {method:'POST'});
  const d = await r.json();
  loadModels();
}

load();
loadModels();
loadAllProviders();
loadCurrentModels();
// 联动：可用模型 textarea 改动时刷新「默认使用」下拉
document.getElementById('c-models').addEventListener('input', fillCustomDefaultOptions);
// 联动：可用模型 textarea（切换供应商卡片）改动时刷新「默认模型」下拉
document.getElementById('b-models').addEventListener('input', function(){
  const models = this.value.split('\\n').map(s => s.trim()).filter(Boolean);
  renderModelOptions(models, false);
});
// 联动：切换供应商时刷新模型 + 显示/隐藏 apikey 输入框
document.getElementById('b-supplier').addEventListener('change', function(){
  fillBuiltinModels();
  const sel = currentSelection();
  const row = document.getElementById('apikey-row');
  const activePaths = new Set((CURRENT_MODELS.providers||[]).filter(p => !p.is_custom).map(p => p.provider_name));
  const isConfigured = sel && (
    (sel.kind === 'custom')
      ? (CURRENT_MODELS.providers||[]).some(p => p.is_custom && p.supplier === sel.key && p.baseurl)
      : activePaths.has(sel.path)
  );
  if(sel && !isConfigured){
    row.style.display = 'block';
  } else {
    row.style.display = 'none';
    document.getElementById('b-apikey').value = '';
  }
});
</script>
</body></html>"""

    async def admin_ui(request: Request) -> HTMLResponse:
        """GET /admin → Web UI 面板（浏览器管理 key）"""
        return HTMLResponse(ADMIN_HTML, status_code=200)

    async def api_admin_keys(request: Request):
        """GET /api/admin/keys → 列出 MCP 池的 key（脱敏显示）。
        面板 key 不走数据库（存服务器 txt 文件），不在这里管理。"""
        return JSONResponse({"ok": True, "mcp": auth.list_keys(auth.POOL_MCP)})

    async def api_admin_keys_add(request: Request):
        """POST /api/admin/keys/add?label=备注 → 新建 MCP 工具 key（sk-xxx，满 10 个自动删最旧）。
        返回 {ok, key:'sk-xxx'}，明文 key 仅此刻返回一次。"""
        label = request.query_params.get("label", "").strip()
        new_key = auth.add_key(label, pool=auth.POOL_MCP)
        return JSONResponse({
            "ok": True,
            "key": new_key,
            "mcp": auth.list_keys(auth.POOL_MCP),
        })

    async def api_admin_keys_delete(request: Request):
        """POST /api/admin/keys/delete?id=3 或 ?prefix=sk-ab12cd34 → 删除指定 MCP key"""
        q = request.query_params
        kid = q.get("id", "")
        prefix = q.get("prefix", "")
        if not kid and not prefix:
            return JSONResponse({"ok": False, "error": "缺少 id 或 prefix 参数"}, status_code=400)
        ok = auth.delete_key(kid if kid else prefix, pool=auth.POOL_MCP)
        return JSONResponse({
            "ok": ok,
            "mcp": auth.list_keys(auth.POOL_MCP),
        })

    # ---------- 模型配置 API（面板用） ----------

    def _model_status() -> dict:
        """读取 models.json 当前模型状态：自定义/内置各有哪些供应商、是否在用。"""
        from .config import MODELS_FILE
        import json as _json
        if not MODELS_FILE.exists():
            return {"ok": False, "error": "models.json 不存在"}
        try:
            data = _json.loads(MODELS_FILE.read_text(encoding="utf-8"))
        except Exception as e:
            return {"ok": False, "error": f"models.json 解析失败: {e}"}
        model_config = (data.get("配置部分", {}).get("1", {}).get("模型配置", {})) or {}
        custom, builtin = [], []
        for supplier, scfg in model_config.items():
            if not isinstance(scfg, dict):
                continue
            if "baseurl" in scfg:
                custom.append(supplier)
            elif "供应商名字" in scfg:
                builtin.append(supplier)
        return {
            "ok": True,
            "custom": custom,
            "builtin": builtin,
            "snapshots": auth.list_snapshots(),
        }

    async def api_admin_models(request: Request):
        """GET /api/admin/models → 当前模型配置状态 + 可撤销的 snapshot 列表。"""
        return JSONResponse(_model_status())

    async def api_admin_models_disable(request: Request):
        """POST /api/admin/models/disable?kind=builtin|custom → 停用一类供应商。
        停用前把 models.json 当前完整内容存进 DB snapshot（可撤销）。
        kind=builtin 停用内置（保留自定义）；kind=custom 停用自定义（保留内置）。"""
        kind = request.query_params.get("kind", "").strip()
        if kind not in ("builtin", "custom"):
            return JSONResponse({"ok": False, "error": "kind 只能是 builtin 或 custom"}, status_code=400)
        # 先存 snapshot（停用前状态），再改盘
        snap = auth.save_models_snapshot(reason=f"停用{kind}", disabled_kind=kind)
        result = config.disable_provider_kind(kind)
        if not result["ok"]:
            return JSONResponse(result, status_code=400)
        return JSONResponse({
            "ok": True,
            "disabled": result["disabled"],
            "snapshot": snap,
            **_model_status(),
        })

    async def api_admin_models_restore(request: Request):
        """POST /api/admin/models/restore?id=N → 从 DB snapshot 还原 models.json（撤销停用）。"""
        sid = request.query_params.get("id", "").strip()
        if not sid.isdigit():
            return JSONResponse({"ok": False, "error": "缺少 id 参数"}, status_code=400)
        result = auth.restore_snapshot(int(sid))
        if not result["ok"]:
            return JSONResponse(result, status_code=400)
        return JSONResponse({"ok": True, **_model_status()})

    async def api_admin_models_del_snap(request: Request):
        """POST /api/admin/models/del-snap?id=N → 丢弃某个 snapshot（不还原）。"""
        sid = request.query_params.get("id", "").strip()
        if not sid.isdigit():
            return JSONResponse({"ok": False, "error": "缺少 id 参数"}, status_code=400)
        ok = auth.delete_snapshot(int(sid))
        return JSONResponse({"ok": ok, **_model_status()})

    # ---------- 当前模型展示 / 添加自定义模型 / 切换内置默认模型 ----------

    async def api_admin_models_current(request: Request):
        """GET /api/admin/models/current → 当前模型配置详情（供应商/可用模型/默认使用/实际生效）。"""
        result = config.get_current_models()
        return JSONResponse(result, status_code=200 if result["ok"] else 400)

    async def api_admin_models_add_custom(request: Request):
        """POST /api/admin/models/add-custom → 添加/更新自定义供应商。
        参数走查询串：baseurl、apikey、max_token、models（换行分隔）、default_model、force。
        force=1 时跳过连通性验证强制保存（前端弹窗里用户选"强制保存"时带上）。"""
        q = request.query_params
        cfg = {
            "baseurl": q.get("baseurl", ""),
            "apikey": q.get("apikey", ""),
            "max_token": q.get("max_token", ""),
            "models": q.get("models", "").splitlines(),
            "default_model": q.get("default_model", ""),
        }
        force = q.get("force", "") in ("1", "true", "yes")
        result = config.add_custom_provider(cfg, force=force)
        status = 200 if result["ok"] else (409 if result.get("need_confirm") else 400)
        return JSONResponse(result, status_code=status)

    async def api_admin_models_set_default(request: Request):
        """POST /api/admin/models/set-default?supplier=xx&model=xx&apikey=xx → 改供应商默认模型。
        apikey 可选：传入时覆盖该供应商已配置的 key（切换供应商验证通过后用新 key）。"""
        supplier = request.query_params.get("supplier", "").strip()
        model = request.query_params.get("model", "").strip()
        apikey = request.query_params.get("apikey", "")
        if not supplier or not model:
            return JSONResponse({"ok": False, "error": "缺少 supplier 或 model 参数"}, status_code=400)
        result = config.set_builtin_default(supplier, model, apikey=apikey if apikey.strip() else None)
        return JSONResponse(result, status_code=200 if result["ok"] else 400)

    async def api_admin_models_verify_supplier(request: Request):
        """GET /api/admin/models/verify-supplier?supplier=xx&model=xx&apikey=xx → 供应商连通性验证。
        apikey 可选：不传用 models.json 里已配置的 key；传入则用传入的验证。"""
        supplier = request.query_params.get("supplier", "").strip()
        model = request.query_params.get("model", "").strip()
        apikey = request.query_params.get("apikey", "")
        if not supplier:
            return JSONResponse({"ok": False, "error": "缺少 supplier 参数"}, status_code=400)
        result = config.verify_supplier(supplier, model or None, apikey=apikey if apikey.strip() else None)
        return JSONResponse(result, status_code=200 if result["ok"] else 400)

    async def api_admin_models_fetch(request: Request):
        """GET /api/admin/models/fetch → 拉取模型列表，两种用法：
        1) baseurl=xx&apikey=xx → 直接按地址打 {base}/models（自定义供应商）
        2) path=供应商.json路径&apikey=xx → 先查 URL 再打 /models（切换新供应商用）"""
        baseurl = request.query_params.get("baseurl", "").strip()
        path = request.query_params.get("path", "").strip()
        apikey = request.query_params.get("apikey", "").strip()
        if not apikey:
            return JSONResponse({"ok": False, "error": "apikey 不能为空"}, status_code=400)
        if path:
            # 按 供应商.json 路径查 URL
            RESOLVER.reload()
            base_url = RESOLVER._find_provider_url(path)
            if not base_url:
                return JSONResponse({"ok": False, "error": f"供应商.json 里找不到「{path}」的 URL"}, status_code=400)
            baseurl = base_url
        if not baseurl:
            return JSONResponse({"ok": False, "error": "缺少 baseurl 或 path 参数"}, status_code=400)
        result = config.fetch_remote_models(baseurl, apikey)
        return JSONResponse(result, status_code=200 if result["ok"] else 400)

    async def api_admin_models_refresh(request: Request):
        """GET /api/admin/models/refresh?supplier=xx&apikey=xx(可选) → 拉取指定供应商的模型列表。
        apikey 不传 → 用 models.json 里该供应商已配置的 key（当前供应商拉模型不用重新填 key）。"""
        supplier = request.query_params.get("supplier", "").strip()
        apikey = request.query_params.get("apikey", "")
        if not supplier:
            return JSONResponse({"ok": False, "error": "缺少 supplier 参数"}, status_code=400)
        result = config.refresh_supplier_models(supplier, apikey=apikey if apikey.strip() else None)
        return JSONResponse(result, status_code=200 if result["ok"] else 400)

    async def api_admin_models_all_providers(request: Request):
        """GET /api/admin/models/all-providers → 列出 供应商.json 里的全部供应商。
        返回按完整路径 A-Z 排序的列表（当前在用的置顶由前端处理）。"""
        result = config.list_all_providers()
        if result["ok"]:
            # 按完整路径排序（不是按最后一段名字），保证「国产/mimo/...」和「国产/中国电信/...」
            # 这种同前缀的路径按字母顺序连贯排列，不会出现 z 开头夹在 m 前面的乱序
            result["providers"].sort(key=lambda p: config._sort_key(p["path"]))
        return JSONResponse(result, status_code=200 if result["ok"] else 400)

    async def api_admin_models_verify_path(request: Request):
        """GET /api/admin/models/verify-path?path=供应商.json路径&apikey=xx → 验证任意供应商连通性。
        与 verify-supplier 不同：这个直接按 供应商.json 路径验证，不需要 models.json 里已配置。
        先试 chat/completions（通用模型名），若厂家没有该模型（404/模型不可用），
        回退打 /models 接口验证——能列出模型就算 apikey+URL 连通。"""
        path = request.query_params.get("path", "").strip()
        apikey = request.query_params.get("apikey", "").strip()
        if not path or not apikey:
            return JSONResponse({"ok": False, "error": "缺少 path 或 apikey 参数"}, status_code=400)
        # 查该路径的 URL
        RESOLVER.reload()
        base_url = RESOLVER._find_provider_url(path)
        if not base_url:
            return JSONResponse({"ok": False, "error": f"供应商.json 里找不到「{path}」的 URL"}, status_code=400)
        # 1) 先试 chat/completions（通用模型名，验证 apikey + URL + 对话能力）
        result = config.verify_provider_connection(base_url, apikey, "gpt-4o-mini", timeout=25)
        if result["ok"]:
            return JSONResponse(result)
        err = str(result.get("error", ""))
        # 2) 厂家没有 gpt-4o-mini 这类模型 → 回退打 /models 验证 apikey+URL 连通
        if "404" in err or "not available" in err.lower() or "model" in err.lower():
            fetched = config.fetch_remote_models(base_url, apikey, timeout=25)
            if fetched.get("ok"):
                n = len(fetched.get("models", []))
                return JSONResponse({"ok": True, "reply": f"(连通正常，/models 拉到 {n} 个模型)"})
            return JSONResponse({"ok": False, "error": f"模型不可用且 /models 也验证失败: {fetched.get('error', '')[:150]}"}, status_code=400)
        return JSONResponse(result, status_code=400)

    async def api_admin_models_switch(request: Request):
        """POST /api/admin/models/switch?path=供应商.json路径&apikey=xx → 切换到任意供应商。
        写入 models.json（新建或更新条目），模型列表不传则自动拉 /models。"""
        q = request.query_params
        path = q.get("path", "").strip()
        apikey = q.get("apikey", "").strip()
        models_raw = q.get("models", "")
        models = [m.strip() for m in models_raw.splitlines() if m.strip()] if models_raw else None
        if not path or not apikey:
            return JSONResponse({"ok": False, "error": "缺少 path 或 apikey 参数"}, status_code=400)
        result = config.switch_provider(path, apikey, models=models)
        return JSONResponse(result, status_code=200 if result["ok"] else 400)

    from starlette.routing import Route as _Route

    # 放行 DNS 重绑定防护的 Host 校验：允许「公网IP:端口」「IP:任意端口」「本机回环」三类 Host。
    # 外网客户端（opencode/workbuddy remote）用 43.153.203.46:12345 直连时，
    # 若不做此配置会被 SDK 的 TransportSecurityMiddleware 拦成 421 Invalid Host。
    # key 校验由外层 AuthMiddleware 负责，这里只放开 Host 白名单，不削弱鉴权。
    from mcp.server.transport_security import TransportSecuritySettings
    host_arg = "0.0.0.0" if args.host == "0.0.0.0" else args.host
    _allowed_hosts = [
        f"{args.host}:*",   # 当前启动 host（含端口通配）
        f"{host_arg}:*",    # 0.0.0.0:* 形式
        "127.0.0.1:*",
        "localhost:*",
        "[::1]:*",
    ]
    # 按命令行 --public-ip 显式追加公网 IP（部署到服务器时用）
    public_ip = getattr(args, "public_ip", None)
    if public_ip:
        _allowed_hosts.append(f"{public_ip}:*")
    _security_settings = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=_allowed_hosts,
        allowed_origins=[],  # 允许任意 Origin（API 调用不强制同源）
    )

    # 用 SDK 自带的 custom_starlette_routes 挂管理面板（lifespan 由 SDK 统一管理，
    # 不会像外层 Mount 那样打断 MCP 会话管理器的初始化）
    app = server.streamable_http_app(
        streamable_http_path=args.mcp_path,
        transport_security=_security_settings,
        custom_starlette_routes=[
            _Route("/admin", endpoint=admin_ui, methods=["GET"]),
            _Route("/api/admin/keys", endpoint=api_admin_keys, methods=["GET"]),
            _Route("/api/admin/keys/add", endpoint=api_admin_keys_add, methods=["POST"]),
            _Route("/api/admin/keys/delete", endpoint=api_admin_keys_delete, methods=["POST"]),
            _Route("/api/admin/models", endpoint=api_admin_models, methods=["GET"]),
            _Route("/api/admin/models/disable", endpoint=api_admin_models_disable, methods=["POST"]),
            _Route("/api/admin/models/restore", endpoint=api_admin_models_restore, methods=["POST"]),
            _Route("/api/admin/models/del-snap", endpoint=api_admin_models_del_snap, methods=["POST"]),
            _Route("/api/admin/models/current", endpoint=api_admin_models_current, methods=["GET"]),
            _Route("/api/admin/models/add-custom", endpoint=api_admin_models_add_custom, methods=["POST"]),
            _Route("/api/admin/models/set-default", endpoint=api_admin_models_set_default, methods=["POST"]),
            _Route("/api/admin/models/verify-supplier", endpoint=api_admin_models_verify_supplier, methods=["GET"]),
            _Route("/api/admin/models/all-providers", endpoint=api_admin_models_all_providers, methods=["GET"]),
            _Route("/api/admin/models/verify-path", endpoint=api_admin_models_verify_path, methods=["GET"]),
            _Route("/api/admin/models/refresh", endpoint=api_admin_models_refresh, methods=["GET"]),
            _Route("/api/admin/models/switch", endpoint=api_admin_models_switch, methods=["POST"]),
            _Route("/api/admin/models/fetch", endpoint=api_admin_models_fetch, methods=["GET"]),
        ],
    )

    # 鉴权中间件：本地/内网免 key，外网强制 Bearer key。
    # 用 Starlette BaseHTTPMiddleware 套在 panel_app 外面。中间件在 lifespan 之上，
    # lifespan 事件照常传递给底层 MCP app，会话管理器正常初始化。
    from starlette.middleware.base import BaseHTTPMiddleware

    class AuthMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request: Request, call_next):
            client_ip = request.client.host if request.client else None
            if auth.is_local_ip(client_ip):
                # 本地/内网：直接放行
                return await call_next(request)
            # 外网：按路径决定查哪种 key，两种 key 彻底分家
            #   /mcp  端点 → mcp 池（sk-xxx OpenAI 标准格式，真正给 MCP 工具干活的 key，Bearer 头）
            #   /admin → 面板 key（任意 txt 文件里的明文，?token= 查询串）
            # 跨 key 一律 401：面板 key 拿去请求 /mcp 不行，MCP key 开不了 /admin。
            path = request.url.path
            is_admin_path = path.startswith("/admin") or path.startswith("/api/admin")

            if is_admin_path:
                # 面板鉴权：读服务器上 txt 文件（如 001.txt）内容，与 ?token= 逐字比对。
                # 文件由 MCP_PANEL_KEY_FILE 环境变量或部署目录第一个 .txt 决定。
                token = request.query_params.get("token", "")
                if not auth.check_panel_key(token):
                    body = ('{"error":{"message":"401 Unauthorized：外网访问 /admin 面板，'
                             '需把面板 key 文件（服务器任意 txt，如 001.txt）的内容拼到 url/admin?token= 后面。'
                             '本地/内网免 key。"}}').encode("utf-8")
                    return Response(content=body, status_code=401, media_type="application/json")
                return await call_next(request)

            # /mcp 等 MCP 端点：强制 sk-xxx Bearer key（mcp 池）
            bearer = request.headers.get("Authorization", "")
            bearer = bearer[7:] if bearer.lower().startswith("bearer ") else ""
            if not auth.check_key(bearer, pool=auth.POOL_MCP):
                body = ('{"error":{"message":"401 Unauthorized：外网请求需 Bearer key，'
                         '本地/内网免 key。MCP 客户端在 mcp.json 的 headers.Authorization 里配 '
                         '"Bearer sk-xxx"（sk- 开头 OpenAI 标准格式，与面板 txt 里的 key 不是同一把）。"}}').encode("utf-8")
                return Response(content=body, status_code=401, media_type="application/json")
            return await call_next(request)

    app.add_middleware(AuthMiddleware)

    import uvicorn
    print(f"[multimodal-mcp] 端点: http://{args.host}:{args.port}{args.mcp_path}  管理面板: http://{args.host}:{args.port}/admin", file=sys.stderr)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
