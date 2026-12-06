"""把 OpenAI 格式的请求转换成发给 Muse 的内容：模型名映射、多轮消息合并、生图与生视频的提示词。

提示词模板移植自 Muse4AI（MIT License, Copyright (c) 2026 Andrew Babo）
desktop/src/main/adapter/muse/selectors.ts 中的 buildMessage。Muse 没有模式按钮，靠消息文字决定生成什么。
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass, field
from typing import Optional

from .errors import RequestError

TEXT_MAX = 32000          # 单条文字消息的长度上限

MODELS = [
    {"id": "muse-chat", "object": "model", "owned_by": "muse", "kind": "chat"},
    {"id": "muse-image", "object": "model", "owned_by": "muse", "kind": "image"},
    {"id": "muse-video", "object": "model", "owned_by": "muse", "kind": "video"},
]
# 常见的其他厂商模型名一律映射到对话模型，方便现有项目不改配置直接接入
_ALIASES = {
    "gpt-3.5-turbo": "muse-chat", "gpt-4": "muse-chat", "gpt-4o": "muse-chat", "gpt-4o-mini": "muse-chat",
    "gpt-4.1": "muse-chat", "gpt-5": "muse-chat", "o1": "muse-chat", "o3": "muse-chat", "o4-mini": "muse-chat",
    "claude-sonnet-4": "muse-chat", "claude-opus-4": "muse-chat", "claude-3-5-sonnet": "muse-chat",
    "deepseek-chat": "muse-chat", "deepseek-reasoner": "muse-chat", "qwen-max": "muse-chat",
    "gemini-pro": "muse-chat", "dall-e-3": "muse-image", "dall-e-2": "muse-image", "sora": "muse-video",
    "veo": "muse-video", "kling": "muse-video",
}
_DATA_URL = re.compile(r"^data:([^;,]+)?(?:;[^,]*)?;base64,(.+)$", re.S)


def resolve_model(name: Optional[str]) -> tuple[str, str]:
    """模型名 -> (本服务的模型编号, 类型)。未指定的模型名按对话处理。"""
    key = (name or "").strip().lower() or "muse-chat"
    model = _ALIASES.get(key, key)
    for m in MODELS:
        if m["id"] == model:
            return m["id"], m["kind"]
    return "muse-chat", "chat"


@dataclass
class Attachment:
    data: bytes
    mime: str
    filename: str


@dataclass
class Flattened:
    prompt: str
    images: list[Attachment] = field(default_factory=list)
    files: list[Attachment] = field(default_factory=list)


def _decode_data_url(url: str) -> Optional[tuple[bytes, str]]:
    m = _DATA_URL.match(url.strip())
    if not m:
        return None
    mime = (m.group(1) or "image/png").strip().lower()
    try:
        return base64.b64decode(m.group(2)), mime
    except (ValueError, TypeError):
        return None


def _ext(mime: str, default: str) -> str:
    return {"image/png": ".png", "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/webp": ".webp",
            "image/gif": ".gif", "video/mp4": ".mp4", "text/csv": ".csv", "text/plain": ".txt",
            "application/pdf": ".pdf", "application/json": ".json"}.get(mime, default)


def _collect(part, images: list, files: list, n: int) -> bool:
    """处理消息里的一个多段内容，返回是否处理了。"""
    if not isinstance(part, dict):
        return False
    image_url = part.get("image_url")
    if isinstance(image_url, dict) and isinstance(image_url.get("url"), str):
        decoded = _decode_data_url(image_url["url"])
        if decoded:
            n += 1
            images.append(Attachment(decoded[0], decoded[1], f"image{n}{_ext(decoded[1], '.png')}"))
        return True
    if part.get("type") == "input_file" and isinstance(part.get("file_data"), str):
        decoded = _decode_data_url(part["file_data"])
        name = str(part.get("filename") or f"file{n + 1}")
        if decoded:
            n += 1
            files.append(Attachment(decoded[0], decoded[1], name))
        return True
    if part.get("type") == "file" and isinstance(part.get("file_id"), str):
        # 本服务不保存上传文件，调用方应直接传文件内容
        raise RequestError("不支持 file_id，请直接传文件内容（file_data）")
    return False


def flatten_messages(messages: list, prompt: Optional[str] = None) -> Flattened:
    """把多轮消息合并成一段提示词，并抽出其中的图片与文件。

    没有 messages 时直接使用 prompt。对话历史按"角色: 内容"逐条拼接，
    最后一条用户消息作为当前的提问。
    """
    images: list[Attachment] = []
    files: list[Attachment] = []
    if not messages:
        text = (prompt or "").strip()
        return Flattened(prompt=text[:TEXT_MAX], images=images, files=files)

    lines: list[str] = []
    system_parts: list[str] = []
    last_user_text = ""
    n = 0
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "user").strip().lower()
        content = msg.get("content")
        texts: list[str] = []
        if isinstance(content, str):
            texts.append(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                    texts.append(part["text"])
                elif _collect(part, images, files, n):
                    continue
        text = "\n".join(t for t in texts if t).strip()
        if not text and not images and not files:
            continue
        if role == "system":
            system_parts.append(text)
            continue
        if role == "user":
            last_user_text = text
            lines.append(f"User: {text}")
        elif role == "assistant":
            lines.append(f"Assistant: {text}")
        else:
            lines.append(f"{role.capitalize()}: {text}")

    header = ("\n".join(f"{s}" for s in system_parts) + "\n\n") if system_parts else ""
    if len(lines) <= 1:
        body = last_user_text
    else:
        body = "\n".join(lines) + "\n\n请只回答最后一条 User 消息，不要复述前面的内容。"
    return Flattened(prompt=(header + body)[:TEXT_MAX], images=images, files=files)


_SIZE_RATIO = {
    "1024x1024": "1:1", "1024x1792": "9:16", "1792x1024": "16:9", "512x512": "1:1",
    "256x256": "1:1", "768x768": "1:1",
}


def aspect_ratio(size: Optional[str]) -> str:
    """把常见尺寸或比例写法统一成 w:h；无法识别时返回空。"""
    size = (size or "").strip().lower()
    if not size:
        return ""
    if size in _SIZE_RATIO:
        return _SIZE_RATIO[size]
    m = re.fullmatch(r"(\d+)\s*[:x×]\s*(\d+)", size)
    if not m:
        return ""
    w, h = int(m.group(1)), int(m.group(2))
    if not w or not h:
        return ""
    if w == h:
        return "1:1"
    return "16:9" if w > h else "9:16"


def chat_text(prompt: str) -> str:
    return prompt


def image_text(prompt: str, size: Optional[str], has_reference: bool) -> str:
    ratio = aspect_ratio(size)
    tail = f" Aspect ratio {ratio}." if ratio else ""
    if has_reference:
        return f"Edit the attached image: {prompt}{tail}"
    return f"Generate an image: {prompt}{tail}"


def video_text(prompt: str, size: Optional[str], seconds: Optional[float], has_reference: bool) -> str:
    ratio = aspect_ratio(size)
    tail = f" Aspect ratio {ratio}." if ratio else ""
    try:
        secs = float(seconds) if seconds else 0
    except (TypeError, ValueError):
        secs = 0
    if 0 < secs < 60:
        tail += f" Duration: about {secs:g} seconds."
    if has_reference:
        return f"Animate the attached image into a short video, using it as the first frame: {prompt}{tail}"
    return f"Generate a short video: {prompt}{tail}"
