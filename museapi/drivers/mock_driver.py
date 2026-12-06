"""离线模拟实现：不连接任何服务，返回固定的文字和文件。只用于测试与演示。"""

from __future__ import annotations

import base64
import threading
import time
from typing import Callable, Optional

from .. import errors
from .base import Driver, TurnRequest, TurnResult

# 一个 1x1 像素的合法 PNG
PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)
FAKE_MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


class MockDriver(Driver):
    name = "mock"

    def __init__(self, *, delay: float = 0.01, fail_with: Optional[Exception] = None,
                 reply: str = "这是离线模拟的回复。"):
        self.delay = delay
        self.fail_with = fail_with
        self.reply = reply
        self.calls: list[dict] = []

    def run_turn(self, account: dict, req: TurnRequest, cancel: threading.Event,
                 on_delta: Optional[Callable[[str], None]] = None) -> TurnResult:
        self.calls.append({"email": account.get("email"), "kind": req.kind, "text": req.text,
                           "images": len(req.images), "files": len(req.files),
                           "conversation_id": req.conversation_id})
        if self.fail_with is not None:
            raise self.fail_with
        parts = [self.reply[:2], self.reply[2:5], self.reply[5:], f"（收到 {len(req.images)} 张图片、{len(req.files)} 个文件）"]
        text = ""
        for part in parts:
            if cancel.is_set():
                raise errors.JobCancelled()
            text += part
            if req.stream and on_delta:
                on_delta(part)
            time.sleep(self.delay)
        files = []
        if req.kind == "image":
            files.append({"name": "mock.png", "mime": "image/png", "bytes": PNG_1X1})
        elif req.kind == "video":
            files.append({"name": "mock.mp4", "mime": "video/mp4", "bytes": FAKE_MP4})
        return TurnResult(text=text, files=files,
                          conversation_id=req.conversation_id or "mock-session-0001", status="completed")
