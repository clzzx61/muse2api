"""识别 Muse 返回的失败信号，以及代理是否生效。

调用方根据信号决定账号状态（见 museapi.errors.MuseSignalError），不做自动重试。

移植自 Muse4AI（MIT License, Copyright (c) 2026 Andrew Babo）desktop/src/main/adapter/muse/httpProtocol.ts。
"""

from __future__ import annotations

import re

from . import upstream as U

_ANOMALY = re.compile(
    r"unusual (activity|traffic|behaviou?r)|suspicious|temporarily (blocked|restricted|locked|limited|suspended)"
    r"|account (has been |is |was )?(restricted|locked|suspended|disabled|banned)"
    r"|automated (behaviou?r|requests|activity|queries)|we(?:'|’)ve (restricted|limited|blocked)"
    r"|hoạt động bất thường|bị hạn chế",
    re.I,
)
_CHECKPOINT = re.compile(
    r"checkpoint|verify (your|that it(?:'|’)s you)|confirm (your|it(?:'|’)s) (identity|you)"
    r"|security check|xác minh",
    re.I,
)
_LOGIN = re.compile(
    r"log ?in again|sign ?in again|session (has )?expired|not (logged|signed) in|unauthori[sz]ed"
    r"|authentication required|đăng nhập lại",
    re.I,
)
_QUOTA = re.compile(
    r"rate.?limit|too many requests|usage limit|limit (has been )?reached|out of (credits|quota)"
    r"|quota exceeded|hết hạn mức",
    re.I,
)


def classify_signal(status: int | None, code: str | None, message: str | None) -> str | None:
    """把一次失败归为风控信号。

    文本特征优先于状态码；HTTP 429 视为额度用尽；401、403 视为要求重新登录。
    返回 None 表示这不是 Muse 的信号，而是技术性失败。
    """
    text = f"{code or ''} {message or ''}"
    if _ANOMALY.search(text):
        return U.SIGNAL_ANOMALY
    if _CHECKPOINT.search(text):
        return U.SIGNAL_CHECKPOINT
    if status == 429 or _QUOTA.search(text):
        return U.SIGNAL_QUOTA
    if status in (401, 403) or _LOGIN.search(text):
        return U.SIGNAL_LOGIN
    return None


def is_direct(resolved: str) -> bool:
    """代理解析结果里只要出现直连（或为空），就视为流量可能不经代理。"""
    parts = [p.strip().upper() for p in (resolved or "").split(";")]
    return any(p == "DIRECT" or p == "" for p in parts)
