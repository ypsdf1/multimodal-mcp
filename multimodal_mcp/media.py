"""媒体处理：图片/视频/音频 → base64 data URI，按类型构造 OpenAI content part。"""

from __future__ import annotations

import base64
import mimetypes
from pathlib import Path

import requests

# 各媒体的扩展名 → MIME
IMAGE_EXTS = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
    ".tiff": "image/tiff", ".tif": "image/tiff", ".heic": "image/heic",
    ".svg": "image/svg+xml",
}
VIDEO_EXTS = {
    ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
    ".mkv": "video/x-matroska", ".avi": "video/x-msvideo", ".m4v": "video/mp4",
    ".ogv": "video/ogg",
}
AUDIO_EXTS = {
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4",
    ".ogg": "audio/ogg", ".flac": "audio/flac", ".aac": "audio/aac",
    ".wma": "audio/x-ms-wma", ".opus": "audio/opus",
}


def guess_mime(path: str) -> str:
    p = path.lower()
    for table in (IMAGE_EXTS, VIDEO_EXTS, AUDIO_EXTS):
        ext = Path(p).suffix
        if ext in table:
            return table[ext]
    if p.startswith("data:image/"):
        return "image/" + p[11:]
    if p.startswith("data:video/"):
        return "video/" + p[10:]
    if p.startswith("data:audio/"):
        return "audio/" + p[10:]
    mime, _ = mimetypes.guess_type(p)
    if mime:
        return mime
    if p.startswith("data:"):
        return "application/octet-stream"
    return "image/png"  # 图片最常见，兜底


def media_part(media: str, media_type: str) -> dict:
    """单个媒体 → OpenAI content part。

    支持三种输入：
      1. data: URI（已是 base64）→ 原样透传
      2. http(s) URL → 先尝试直链；若上游拒绝（返回 4xx 且提示要 base64），
         由调用方触发 _try_download 转 base64 重试
      3. 本地文件路径 → 读文件 base64 → data URI
    返回的 dict 可直接塞进 OpenAI messages content 数组。
    """
    media = media.strip()
    if not media:
        raise ValueError("媒体内容为空")

    if media.startswith("data:"):
        uri = media
    elif media.startswith(("http://", "https://")):
        uri = None  # URL 直链模式
    else:
        # 本地文件
        p = Path(media).expanduser()
        if not p.is_absolute():
            p = Path.cwd() / p
        if not p.exists():
            raise FileNotFoundError(f"本地文件不存在: {media}")
        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
        mime = guess_mime(str(p))
        uri = f"data:{mime};base64,{b64}"

    if media_type == "image":
        if uri:
            return {"type": "image_url", "image_url": {"url": uri}}
        return {"type": "image_url", "image_url": {"url": media}}
    if media_type == "video":
        if uri:
            return {"type": "image_url", "image_url": {"url": uri}}
        return {"type": "image_url", "image_url": {"url": media}}
    if media_type == "audio":
        if uri:
            return {"type": "input_audio", "input_audio": {"data": uri, "format": _audio_format(uri)}}
        return {"type": "input_audio", "input_audio": {"data": media, "format": "mp3"}}
    raise ValueError(f"未知媒体类型: {media_type}")


def _audio_format(uri: str) -> str:
    """从 data URI 的 MIME 推出 OpenAI input_audio 的 format 字段。"""
    if not uri.startswith("data:"):
        return "mp3"
    mime = uri.split(";", 1)[0][5:]
    table = {
        "audio/mpeg": "mp3", "audio/mp4": "mp4", "audio/wav": "wav",
        "audio/ogg": "ogg", "audio/flac": "flac", "audio/aac": "aac",
    }
    return table.get(mime, "mp3")


def download_to_base64(url: str, timeout: int = 30) -> str:
    """把 http(s) 媒体下载成本地 base64 data URI。

    用于某些上游拒绝 URL 直链（要求 base64）时兜底。
    失败返回 None。
    """
    try:
        resp = requests.get(url, timeout=timeout)
        resp.raise_for_status()
    except requests.RequestException:
        return None
    mime = guess_mime(url)
    # 修正常见 video/mpeg 误判
    if mime == "application/octet-stream":
        ext = Path(url.split("?")[0]).suffix.lower()
        mime = {"mp4": "video/mp4", "mkv": "video/x-matroska", "mov": "video/quicktime",
                "mp3": "audio/mpeg", "wav": "audio/wav"}.get(ext, mime)
    b64 = base64.b64encode(resp.content).decode("ascii")
    return f"data:{mime};base64,{b64}"


def _normalize_media(media: str) -> str:
    """把媒体输入归一化为上游可接受的形态。

    - data: URI → 原样
    - http(s) URL → 原样（由调用方决定是否下载转 base64）
    - 本地文件路径 → 读文件 base64 → data URI
    """
    media = media.strip()
    if media.startswith("data:") or media.startswith(("http://", "https://")):
        return media
    p = Path(media).expanduser()
    if not p.is_absolute():
        p = Path.cwd() / p
    if not p.exists():
        raise FileNotFoundError(f"本地文件不存在: {media}")
    mime = guess_mime(str(p))
    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"
