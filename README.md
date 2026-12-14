# 多模态识别 MCP（multimodal-mcp）

基于 Python + MCP 协议的多模态识别 server。把 models.json 里配置的多模态模型暴露成 MCP 工具，
让非多模态模型能调用它们识别**图片 / 视频 / 音频**。

> 与 OCR 方案不同：这里走的是**真正的多模态模型**，识别精度高，且支持视频、音频
> （OCR 只能读图上的字，读不了音画）。

## 功能

- **4 个 MCP 工具**：`recognize_image` / `recognize_video` / `recognize_audio` / `list_multimodal_models`
- **三种传输**：stdio（本地子进程）、streamable-http（推荐，远程接入）、sse（旧客户端兼容）
- **鉴权**：本地/内网免 key；外网强制 `Authorization: Bearer sk-xxx`（OpenAI 标准格式）
- **Web 管理面板**（`/admin`）：key 管理、模型配置、供应商切换、启停快照撤销
- **模型配置**：读取 models.json（自定义供应商 + 内置供应商），内置供应商 URL 从 供应商.json 按路径查找

## 快速开始

```bash
pip install "mcp[cli]" requests

# 远程模式（streamable-http，推荐）
python -m multimodal_mcp.server --transport streamable-http --host 0.0.0.0 --port 8899

# 本地 stdio 模式
python -m multimodal_mcp.server --transport stdio
```

### 开箱即用启动脚本（自动检测 + 自动装环境）

| 平台 | 脚本 | 说明 |
|------|------|------|
| Windows | `start_mcp.bat` | 双击运行；自动找 Python 3，缺依赖自动 pip 安装（默认源失败切清华镜像） |
| Linux / WSL / macOS | `./start_mcp.sh` | 自动创建 `.venv` 虚拟环境（缺 python3-venv 会先 apt 安装），再装依赖后启动 |

两个脚本都会先检测环境，检测不通过**不会崩**，自动安装缺失的依赖后再启动，做到开箱即用。


### 配置模型

编辑 `models.json`（模板已脱敏，apikey/baseurl 为空）：

- `配置部分.1.模型配置.内置供应商`：填 `供应商名字`（如 `芯片厂商/amd`）+ `apikey` + `可用模型` + `默认使用`
- `配置部分.1.模型配置.自定义供应商`：填 `baseurl` + `apikey` + `可用模型` + `默认使用`
- 内置供应商的 URL 自动从 `供应商.json` 按路径查找（支持分组嵌套、键名模糊匹配）

也可以直接打开 Web 面板操作（见下）。

## Web 管理面板

启动后浏览器访问 `http://127.0.0.1:8899/admin`（本地免 key）。

外网访问时面板 key 拼在 URL 上：`http://你的服务器:端口/admin?token=面板key`
（面板 key 存在服务器上任意 txt 文件里，一行一个，改文件即生效，不用重启）。

面板功能：

| 区块 | 说明 |
|------|------|
| MCP 工具 key | 新建/删除 `sk-xxx` 格式的 MCP 调用 key（上限 10 个，满了自动删最旧） |
| 当前模型 | 各供应商 + 可用模型 + 默认使用 + 生效中标记 |
| 添加自定义模型 | 填 baseurl/apikey/模型列表，可一键「拉取模型」（打 `/models` 接口自动填充） |
| 切换供应商 | 下拉列出 供应商.json 全部供应商（当前置顶、按字母排序），切换时输 key 验证连通性 |
| 模型启停 | 自定义/内置互斥停用，停用前自动存 DB 快照，可随时撤销还原 |

### 两把 key 分家

- **面板 key**：存服务器 txt 文件明文，只用于打开 `/admin` 面板，干不了 MCP 活
- **MCP key**：`sk-` 开头 32 位 hex（OpenAI 标准格式），存 SQLite（sha256 哈希），配在 MCP 客户端的 Bearer 头里
- 两把 key 互不相通；本地/内网 IP（127.0.0.1、192.168.x.x、10.x.x.x、172.16.x.x）都免 key

## MCP 客户端接入

### opencode（opencode.json）

```json
"mcp": {
  "servers": {
    "multimodal": {
      "type": "remote",
      "url": "http://127.0.0.1:8899/mcp",
      "headers": { "Authorization": "Bearer sk-xxx" }
    }
  }
}
```

### workbuddy（mcp.json）

```json
{
  "mcpServers": {
    "multimodal": {
      "url": "http://127.0.0.1:8899/mcp",
      "headers": { "Authorization": "Bearer sk-xxx" }
    }
  }
}
```

本地/内网免 key 时可不配 headers。

## 工具参数

| 参数 | 必填 | 说明 |
|------|------|------|
| `media` | 是 | 本地文件路径 / http(s) URL / `data:image/...;base64,...` 数据URI |
| `prompt` | 否 | 自定义识别指令，不填用默认指令 |
| `model` | 否 | 指定识别模型，不填用 models.json「默认使用」 |

> 注意：远程部署时 `media` 传本地路径指的是**服务器上的文件**；远程调用建议用 URL 直链或 base64。

## 部署（服务器 + 守护进程）

```bash
# /www/wwwroot/multimodal-mcp/ 下放置代码
export MCP_AUTH_DB=/www/wwwroot/multimodal-mcp/mcp_auth.db
export MCP_PANEL_KEY_FILE=/www/wwwroot/multimodal-mcp/001.txt   # 面板 key 文件（可选，默认找目录下第一个 .txt）
python -m multimodal_mcp.server --transport streamable-http --host 0.0.0.0 --port 12345 --public-ip 你的公网IP
```

`--public-ip` 把公网 IP 加入 Host 白名单（MCP SDK 的 DNS 重绑定防护，不加外网直连会 421）。

守护进程示例（daemon.sh 崩溃自动拉起）：

```bash
#!/bin/bash
while true; do
  /path/to/start.sh
  sleep 5
done
```

## 许可证

[GPL-3.0](LICENSE) —— 传递接力棒精神：任何人都可以自由使用、修改、分发，
但衍生作品必须同样以 GPL-3.0 开源，让代码和知识永远留在自由的世界里。
