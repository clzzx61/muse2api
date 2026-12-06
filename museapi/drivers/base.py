"""对接层的统一接口。上层（任务队列、对外接口）只依赖这里，不关心具体怎么连到 Muse。"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Callable, Optional


@dataclass
class Attachment:
    """随消息一起发送的附件。"""
    data: bytes
    mime: str
    filename: str


@dataclass
class TurnRequest:
    """一轮对话请求。text 是最终发给 Muse 的文字（生图、生视频已套用提示词模板）。"""
    kind: str                                  # chat | image | video
    text: str
    images: list[Attachment] = field(default_factory=list)
    files: list[Attachment] = field(default_factory=list)
    conversation_id: str = ""                  # 续聊时传入上一轮返回的会话编号
    stream: bool = False                       # 对话类型：是否需要边生成边回调文字


@dataclass
class TurnResult:
    text: str = ""
    files: list[dict] = field(default_factory=list)   # [{name, mime, bytes}]
    conversation_id: str = ""
    status: str = ""


class Driver:
    """所有对接方式必须遵守的接口。"""

    name = "base"

    def run_turn(self, account: dict, req: TurnRequest, cancel: threading.Event,
                 on_delta: Optional[Callable[[str], None]] = None) -> TurnResult:
        """用一个账号完成一轮请求。

        on_delta：对话类型边生成边回调新增的文字。
        取消：cancel 被置位后应尽快停止，并抛出 errors.JobCancelled。
        """
        raise NotImplementedError
