"""向 OpenAI 兼容端点发起多模态识别请求。"""

from __future__ import annotations

import json

import requests

from .config import RESOLVER, Endpoint
from .media import media_part, download_to_base64, _normalize_media

RECOGNITION_PROMPT = (
    "你是一名多模态识别专家。请仔细观察提供的 {media_desc}，"
    "用简体中文输出：\n"
    "1. 完整文字内容（逐字转录，保留原文语言，不要翻译）；\n"
    "2. 画面/声音关键信息（人物、场景、物品、字幕、台词、声音内容等）；\n"
    "3. 如有图表/代码/公式，结构化还原。\n"
    "直接输出识别结果，不要多余解释。"
)

AUDIO_PROMPT = (
    "请完整转录这段音频中的所有语音内容（逐字，保留原文语言，不要翻译），"
    "并简要说明音频中可听见的非语音信息（背景音乐、环境声、情绪等）。"
)


def _extract_content(data: dict) -> str | None:
    try:
        choices = data.get("choices") or []
        if not choices:
            return None
        msg = choices[0].get("message") or {}
        content = msg.get("content")
        if isinstance(content, list):  # 部分网关返回分段 content
            parts = [c.get("text", "") for c in content if isinstance(c, dict)]
            content = "".join(parts)
        if content and str(content).strip():
            return str(content)
    except (AttributeError, IndexError, TypeError):
        pass
    return None


def recognize(
    media: str,
    media_type: str,
    prompt: str | None = None,
    model: str | None = None,
    timeout: int = 180,
) -> dict:
    """执行一次多模态识别。

    返回 dict: ok / result / model / provider / error
    """
    ep = RESOLVER.resolve(model)
    if ep is None:
        avail = [e["model"] for e in RESOLVER.list_models()]
        return {
            "ok": False,
            "error": (
                f"模型 '{model or '(未指定)'}' 在 models.json 中找不到端点。"
                f"可用模型: {', '.join(avail) if avail else '（无）'}"
            ),
        }

    # 媒体解析（本地文件不存在 / 空媒体等错误 → 返回错误信息，不抛异常打断 MCP 调用）
    try:
        if media_type == "audio":
            default_prompt = AUDIO_PROMPT
            parts = [media_part(media, "audio")]
            text = prompt or default_prompt
        else:
            default_prompt = RECOGNITION_PROMPT.format(
                media_desc="图片" if media_type == "image" else "视频"
            )
            parts = [media_part(media, media_type)]
            text = prompt or default_prompt
    except FileNotFoundError as e:
        return {
            "ok": False,
            "error": (
                f"媒体处理失败: {e}。注意：本服务运行在服务器上，传「本地文件路径」时"
                "路径必须是服务器上的文件（如 /www/wwwroot/... 或 Windows 本机路径仅在本地模式有效）。"
                "远程调用请改用 http(s) 图片直链或 data:image/...;base64,... 数据URI。"
            ),
        }
    except ValueError as e:
        return {"ok": False, "error": f"媒体处理失败: {e}"}

    messages = [
        {"role": "user", "content": parts + [{"type": "text", "text": text}]}
    ]

    url = RESOLVER.build_request_url(ep)
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "Authorization": f"Bearer {ep.api_key}",
    }

    def _build_body(part_media_value: str, part_type: str) -> dict:
        """按指定媒体值构造请求体。本地路径自动转 base64 data URI。"""
        from .media import _normalize_media
        normalized = _normalize_media(part_media_value)
        if part_type == "input_audio":
            from .media import _audio_format
            content_parts = [{"type": "input_audio", "input_audio": {"data": normalized, "format": _audio_format(normalized)}}]
        else:
            content_parts = [{"type": "image_url", "image_url": {"url": normalized}}]
        content_parts.append({"type": "text", "text": text})
        return {"model": ep.model, "messages": [{"role": "user", "content": content_parts}]}

    part_type = "input_audio" if media_type == "audio" else "image_url"

    def _post(body: dict) -> dict:
        try:
            return requests.post(url, json=body, headers=headers, timeout=timeout)
        except requests.exceptions.Timeout:
            raise TimeoutError(f"请求超时（{timeout}s）: {url}")
        except requests.exceptions.RequestException as e:
            raise ConnectionError(f"网络异常: {e}")

    def _finish(resp) -> dict:
        if resp.status_code == 200:
            try:
                data = resp.json()
            except json.JSONDecodeError:
                return {"ok": False, "error": f"响应非 JSON: {resp.text[:500]}", "model": ep.model}
            content = _extract_content(data)
            if content is None:
                return {
                    "ok": False,
                    "error": "模型未返回有效文本内容（该模型可能不支持此媒体类型），请换一个支持 "
                             f"{media_type} 的模型。原始响应: {json.dumps(data, ensure_ascii=False)[:500]}",
                    "model": ep.model, "provider": ep.provider_name,
                }
            return {"ok": True, "result": content, "model": ep.model, "provider": ep.provider_name, "usage": data.get("usage")}
        return {"ok": False, "error": f"HTTP {resp.status_code}: {resp.text[:800]}",
                "model": ep.model, "provider": ep.provider_name, "url": url}

    try:
        # 第一次：按原始输入（本地→base64 / URL→直链 / dataURI 透传）
        resp = _post(_build_body(media, part_type))
        result = _finish(resp)
        if result["ok"]:
            return result

        # 上游拒收 URL 直链（要求 base64）→ 下载媒体转 base64 重试一次
        if (media.startswith(("http://", "https://"))
                and "base64" in result.get("error", "").lower() and result["ok"] is False):
            b64 = download_to_base64(media)
            if b64:
                resp2 = _post(_build_body(b64, part_type))
                result2 = _finish(resp2)
                if result2["ok"]:
                    result2["note"] = "上游要求 base64，已自动下载媒体并转 base64 重试成功"
                return result2
        return result
    except TimeoutError as e:
        return {"ok": False, "error": str(e), "model": ep.model, "provider": ep.provider_name}
    except ConnectionError as e:
        return {"ok": False, "error": str(e), "model": ep.model, "provider": ep.provider_name}
