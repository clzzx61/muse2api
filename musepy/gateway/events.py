"""Muse 通道事件与应答的解析：把 Muse 返回的各种字段写法整理成统一的结构。

字段名以 Muse 实际使用的为准，集中在这里，其他模块只用整理后的结果。

移植自 Muse4AI（MIT License, Copyright (c) 2026 Andrew Babo）desktop/src/shared/gateway/events.ts。
"""

from __future__ import annotations

import math
import re
from typing import Any

MEDIA_KEYS = ("images", "videos", "files", "audio")
TEXT_MAX = 8 * 1024 * 1024
RUNNING_STATUS = frozenset({"running", "in_progress", "queued", "pending", "started", "working"})
TERMINAL_STATUS = frozenset({"completed", "failed", "cancelled", "canceled", "error"})
_ATTACHMENT_MARKER = re.compile(r"^\[[a-z][a-z_-]{0,20}:[^\]\n]{1,1000}\]$")
_RAW_PATH = re.compile(r"/(?:media|fs)/raw/(.+)$")


def _is_obj(v: Any) -> bool:
    return isinstance(v, dict)


def _s(v: Any, max_len: int = 2000) -> str | None:
    return v[:max_len] if isinstance(v, str) else None


def _n(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return v if math.isfinite(v) else None


def _first(*vals: Any) -> Any:
    """按顺序取第一个不是 None 的值（对应空值合并，空字符串也算有值）。"""
    for v in vals:
        if v is not None:
            return v
    return None


def workspace_path(p: Any) -> str:
    """文件引用统一成工作区路径：sandbox://…、/fs/raw/…、/media/raw/… 都归到 /workspace/…。"""
    x = str(p or "").rsplit("sandbox://", 1)[-1]
    m = _RAW_PATH.search(x)
    if m:
        x = m.group(1)
    x = x.split("?", 1)[0]
    return x if x.startswith("/") else "/" + x


def _file_of(v: dict) -> dict | None:
    p = _s(v.get("path"), 4000)
    if not p:
        return None
    if not ("/workspace" in p or p.startswith("sandbox://") or "/raw/" in p):
        return None
    return {
        "path": workspace_path(p),
        "mime": _s(_first(v.get("mime"), v.get("mime_type")), 200),
        "byte_len": _n(_first(v.get("byte_len"), v.get("byteLen"), v.get("size"))),
        "name": _s(_first(v.get("name"), v.get("filename"), v.get("file_name")), 400),
    }


def find_files(v: Any, out: list | None = None, seen: set | None = None, depth: int = 0) -> list:
    """找出一个值里全部文件引用，按出现顺序，不重复。"""
    out = [] if out is None else out
    seen = set() if seen is None else seen
    if depth > 10 or v is None:
        return out
    if isinstance(v, list):
        for x in v:
            find_files(x, out, seen, depth + 1)
        return out
    if not _is_obj(v):
        return out
    f = _file_of(v)
    if f and f["path"] not in seen:
        seen.add(f["path"])
        out.append(f)
    for x in v.values():
        if isinstance(x, (dict, list)):
            find_files(x, out, seen, depth + 1)
    return out


def normalise_event(rec: dict, at: float) -> dict:
    """一条通道事件 → status / files / user / done / error / other。"""
    rec = rec if _is_obj(rec) else {}
    p = rec.get("payload") if _is_obj(rec.get("payload")) else {}
    base = {
        "sess": _s(_first(p.get("session_id"), rec.get("session_id")), 100),
        "seq": _n(rec.get("seq")),
        "at": at,
    }
    ev = _s(_first(rec.get("event"), rec.get("type")), 100) or ""
    if ev == "task.status":
        return {**base, "kind": "status", "status": _s(p.get("status"), 50) or ""}
    if ev == "message.user":
        return {**base, "kind": "user"}
    if ev == "delta.message_done":
        return {**base, "kind": "done"}
    if ev == "delta.presentation":
        files: list[dict] = []
        data = p.get("data") if _is_obj(p.get("data")) else {}
        for key in MEDIA_KEYS:
            items = data.get(key)
            if isinstance(items, list):
                for m in items:
                    if _is_obj(m):
                        f = _file_of(m)
                        if f and all(x["path"] != f["path"] for x in files):
                            files.append(f)
        return {**base, "kind": "files", "files": files}
    if ev == "error" or rec.get("error"):
        err = rec.get("error") if _is_obj(rec.get("error")) else (p.get("error") if _is_obj(p.get("error")) else {})
        return {**base, "kind": "error", "error": {
            "code": _s(_first(err.get("code"), err.get("type")), 100),
            "message": _s(_first(err.get("message"), err.get("msg"), rec.get("error")), 300),
        }}
    return {**base, "kind": "other"}


def normalise_ack(last: dict | None) -> dict | None:
    """发送消息后的确认：Muse 实际使用的会话编号、是否新建了对话、是否成功。"""
    if not _is_obj(last):
        return None
    err = last.get("error")
    if isinstance(err, dict):
        error = {"code": _s(_first(err.get("code"), err.get("type")), 100), "message": _s(err.get("message"), 300)}
    elif err:
        error = {"code": None, "message": _s(str(err), 300)}
    else:
        error = None
    return {
        "session_id": _s(last.get("session_id"), 100),
        "is_thread": last.get("is_thread") if isinstance(last.get("is_thread"), bool) else None,
        "ok": last.get("ok") if isinstance(last.get("ok"), bool) else None,
        "error": error,
    }


def strip_attachment_markers(text: str) -> str:
    """去掉用户消息开头逐条标注附件的行，只留下正文。"""
    lines = text.split("\n")
    i = 0
    while i < len(lines) - 1 and _ATTACHMENT_MARKER.match(lines[i]):
        i += 1
    return "\n".join(lines[i:]) if i else text


def normalise_history(data: Any) -> dict | None:
    """对话历史 → 若干轮次。返回 None 表示数据结构与已知的不符。"""
    if not _is_obj(data):
        return None
    result = data.get("result") if _is_obj(data.get("result")) else None
    events = result.get("chat_events") if result and isinstance(result.get("chat_events"), list) else None
    if events is None:
        return None
    turns: list[dict] = []
    cur: dict | None = None
    idx = -1
    unknown_shape = False
    commentary: dict[int, str] = {}
    answered: set[int] = set()
    for raw in events:
        if not _is_obj(raw):
            continue
        name = _s(_first(raw.get("event_name"), raw.get("event")), 100) or ""
        if name == "message.user":
            text = _s(raw.get("display_text"), 40000) or ""
            cur = {
                "user": {
                    "text": text,
                    "prompt": strip_attachment_markers(text),
                    "at_ms": _n(_first(raw.get("created_at_ms"), raw.get("display_text_updated_at_ms"))),
                },
                "assistant": None,
                "status": None,
                "files": [],
            }
            turns.append(cur)
            idx = len(turns) - 1
            continue
        if cur is None:
            continue
        if name == "message.assistant":
            text = raw["display_text"][:TEXT_MAX] if isinstance(raw.get("display_text"), str) else ""
            updated = _n(raw.get("display_text_updated_at_ms"))
            ready = raw.get("display_text_ready") is True
            payload = raw.get("payload") if _is_obj(raw.get("payload")) else {}
            meta = payload.get("metadata") if _is_obj(payload.get("metadata")) else (
                raw.get("metadata") if _is_obj(raw.get("metadata")) else {})
            status = _s(_first(payload.get("status"), raw.get("status")), 50)
            prev = cur["assistant"]
            newest = max((prev or {}).get("updated_at_ms") or 0, updated or 0) or None
            if _s(meta.get("message_kind"), 50) == "commentary":
                # 过场说明（"我来写……"）：只在没有正式回答时充当回答，也不会结束这一轮
                c = commentary.get(idx, "")
                commentary[idx] = (c + "\n\n" + text) if text and c else (text or c)
                if idx in answered:
                    cur["assistant"] = {**prev, "updated_at_ms": newest}
                else:
                    cur["assistant"] = {"text": commentary[idx], "ready": False, "final": False, "updated_at_ms": newest}
            else:
                # 正式回答按顺序拼接；文本标记为就绪时可能仍在输出，只有消息状态终结才算结束
                prev_text = prev["text"] if idx in answered and prev else ""
                answered.add(idx)
                cur["assistant"] = {
                    "text": (prev_text + "\n\n" + text) if prev_text and text else (text or prev_text),
                    "ready": ready,
                    "final": ready and bool(status) and status in TERMINAL_STATUS,
                    "updated_at_ms": newest,
                }
        elif name == "task.status":
            payload = raw.get("payload") if _is_obj(raw.get("payload")) else {}
            st = _s(_first(payload.get("status"), raw.get("status")), 50)
            if st:
                cur["status"] = st
        elif not name and isinstance(raw.get("display_text"), str):
            unknown_shape = True
        find_files(raw, cur["files"], {f["path"] for f in cur["files"]})
    return {"turns": turns, "user_msgs": len(turns), "unknown_shape": unknown_shape}


def normalise_session_list(data: Any) -> list[dict] | None:
    """会话列表 → 编号与状态。返回 None 表示数据结构与已知的不符。"""
    if not _is_obj(data):
        return None
    result = data.get("result") if _is_obj(data.get("result")) else None
    items = result.get("sessions") if result and isinstance(result.get("sessions"), list) else None
    if items is None:
        return None
    out = []
    for raw in items[:200]:
        if not _is_obj(raw):
            continue
        sid = _s(raw.get("session_id"), 100)
        if sid:
            out.append({"id": sid, "status": _s(raw.get("status"), 50), "updated_at_ms": _n(raw.get("updated_at_ms"))})
    return out


def session_says_done(state: dict | None, turn: dict, files: int) -> bool:
    """没有正式回答消息时，用会话状态判断这一轮是否结束。"""
    if not state or not state.get("status") or state["status"] not in TERMINAL_STATUS:
        return False
    if state.get("updated_at_ms") is None:
        return False
    user_at = turn["user"].get("at_ms")
    if user_at is not None and state["updated_at_ms"] < (int(user_at) // 1000) * 1000:
        return False
    if state["status"] != "completed":
        return True
    assistant = turn.get("assistant") or {}
    return files > 0 or bool(assistant.get("text"))


def turn_looks_done(turn: dict) -> bool:
    """从对话历史看这一轮是否结束：任务状态终结，或最新回答已就绪且状态终结。"""
    status = turn.get("status")
    if status and status in RUNNING_STATUS:
        return False
    if status and status in TERMINAL_STATUS:
        return True
    assistant = turn.get("assistant")
    return bool(assistant and assistant.get("ready") and assistant.get("final"))
