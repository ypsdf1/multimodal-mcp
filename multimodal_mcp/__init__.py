"""多模态识别 MCP server（OpenAI 兼容协议）。

把 models.json 里配置的多模态模型暴露成 MCP 工具，
让非多模态模型能调用它们识别图片 / 视频 / 音频。

模块：
  server    MCP 入口（stdio / streamable-http / sse 三种传输）+ Web 管理面板
  config    models.json / 供应商.json 解析，模型解析器 RESOLVER
  recognize 向 OpenAI 兼容端点发起识别请求
  media     媒体 → base64 data URI，按类型构造 content part
  auth      SQLite key 管理（面板 key / MCP key 双池）+ 本地/内网 IP 判定

__version__ = "1.0.0"
"""

__version__ = "1.0.0"
