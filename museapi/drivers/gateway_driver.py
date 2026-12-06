"""直连实现：用账号自己的会话建立加密通道，发送消息、跟踪进度、取回结果文件。

任务流程参考 Muse4AI（MIT License, Copyright (c) 2026 Andrew Babo）
desktop/src/main/httpRunner.ts；回复分类参考 desktop/src/main/adapter/muse/selectors.ts。
"""

from __future__ import annotations

import base64
import re
import threading
import time
import uuid
from typing import Callable, Optional

from musepy.gateway import events as E
from musepy.gateway import signals as S
from musepy.gateway import upstream as U
from musepy.gateway.client import GatewayClient, GatewayError, UploadError
from musepy.gateway.transport import CurlEnv

from .. import errors
from ..session import open_account_session
from .base import Driver, TurnRequest, TurnResult

TIMEOUTS = {"chat": 600.0, "image": 420.0, "video": 1800.0}   # 每类任务的最长等待
POLL_S = 1.0                  # 跟踪进度时读取对话历史的间隔
STABLE_GAP_S = 2.5            # 判断"已经结束"需要连续两次读取结果不变
MEDIA_GRACE_S = 30.0          # 回复已结束但文件还没出现时，再等多久
ACK_WAIT_S = 60.0             # 等发送确认
FILE_MAX_BYTES = 200 * 1024 * 1024
MAX_OUTPUTS = 4
TEXT_MAX = 32000

_AUTH_STATUS = (401, 403)
_GATEWAY_CLASS = {
    "connect_failed": "HTTP_CONNECT_FAILED",
    "stream_lost": "HTTP_STREAM_LOST",
    "protocol_mismatch": "HTTP_PROTOCOL_MISMATCH",
    "fetch_failed": "HTTP_FETCH_FAILED",
}

_QUOTA = re.compile(r"out of credits|usage limit|limit reached|token limit|weekly limit (?:reached|hit)"
                    r"|you've reached your|额度不足|积分不足|达到上限", re.I)
_REFUSED = re.compile(r"\bpolic(?:y|ies)\b|guideline|\bviolat|inappropriate|harmful|sexually|explicit content"
                      r"|against (?:the|our|meta)|not (?:able|allowed|permitted) to (?:create|generate|make|depict)"
                      r"|can(?:'|’)?t (?:create|generate|make|depict) (?:that|this|images? of|videos? of|content)"
                      r"|违反|不当内容|政策", re.I)
_PROVIDER_ERROR = re.compile(
    r"\bupstream\b|\bINTERNAL\b|bad gateway|gateway time-?out|service (?:is |was )?(?:temporarily |currently )?"
    r"(?:unavailable|down|overloaded)|\boverloaded\b|temporarily unavailable|internal (?:server )?error"
    r"|\bserver error\b|technical (?:issue|error|problem|difficult)|unexpected (?:error|issue|problem|glitch)"
    r"|(?:hit|ran into|encountered) (?:an? )?(?:unexpected |internal |technical )?(?:error|glitch|issue|problem)"
    r"|something went wrong|didn(?:'|’)?t (?:generate|render|finish rendering)"
    r"|(?:didn(?:'|’)?t|did not) get (?:a |the )?finished (?:clip|video|image|file)"
    r"|(?:generation|render(?:ing)?) (?:failed|errored|timed out)"
    r"|(?:error|status|http|code|returned|got)\D{0,20}\b5\d\d\b|\b5\d\d\b\D{0,12}(?:error|bad gateway|service|upstream|internal)"
    r"|(?:video|image|media|generation|generator) (?:service|tool|backend|api) (?:failed|errored|returned an error|is down|timed out)"
    r"|服务(?:暂时)?不可用|内部错误|(?:tạo|dựng|xuất) (?:ảnh|hình|video|clip)[^.!?\n]{0,40}(?:không thành công|thất bại|bị lỗi|gặp lỗi)"
    r"|không (?:tạo|dựng|xuất) được (?:ảnh|hình|video|clip)|lỗi kỹ thuật|sự cố kỹ thuật", re.I)
_MEDIA_REPORT = re.compile(r"\.(?:webp|png|jpe?g|mp4|webm)\b|imagine_media|deliverable|generated\s+.*image"
                           r"|verified\s+generated|artifact", re.I)


def classify_reply(text: str) -> str:
    """没有拿到文件时，根据 Muse 的回复判断原因：quota | refused | provider_error | media_pending | unknown。"""
    t = text or ""
    if _QUOTA.search(t):
        return "quota"
    if _REFUSED.search(t):
        return "refused"
    if _PROVIDER_ERROR.search(t):
        return "provider_error"
    if _MEDIA_REPORT.search(t):
        return "media_pending"
    return "unknown"


def wanted_media(kind: str, files: list[dict]) -> list[dict]:
    """一轮结果里符合任务类型的文件（按类型，其次按扩展名）。"""
    if kind == "video":
        return [f for f in files if (f.get("mime") or "").startswith("video/")
                or (not f.get("mime") and re.search(r"\.(mp4|mov|webm)$", f["path"], re.I))]
    if kind == "image":
        return [f for f in files if (f.get("mime") or "").startswith("image/")
                or (not f.get("mime") and re.search(r"\.(png|jpe?g|webp|gif)$", f["path"], re.I))]
    return []


def merge_files(a: list[dict], b: list[dict]) -> list[dict]:
    out = list(a)
    for f in b:
        if all(x["path"] != f["path"] for x in out):
            out.append(f)
    return out


def _same_prompt(a: str, b: str) -> bool:
    norm = lambda s: " ".join((s or "").split())
    return norm(a) == norm(b)


def match_turn(hist: dict, text: str, baseline: Optional[int]) -> tuple[str, Optional[dict]]:
    """在对话历史里找出本次发送的那一轮。返回 (found, 这一轮) / (missing, None) / (ambiguous, None)。"""
    turns = hist.get("turns") or []
    if baseline is None:
        hits = [t for t in turns if _same_prompt(text, t["user"]["text"])
                or (t["user"]["prompt"] != t["user"]["text"] and _same_prompt(text, t["user"]["prompt"]))]
        if len(hits) == 1:
            return "found", hits[0]
        if len(hits) > 1 or turns:
            return ("ambiguous", None) if turns else ("missing", None)
        return "missing", None
    if hist.get("user_msgs", 0) <= baseline:
        return "missing", None
    t = turns[baseline] if baseline < len(turns) else None
    if hist.get("user_msgs") == baseline + 1 and t and (
            _same_prompt(text, t["user"]["text"])
            or (t["user"]["prompt"] != t["user"]["text"] and _same_prompt(text, t["user"]["prompt"]))):
        return "found", t
    return "ambiguous", None


def _error_of(data) -> tuple[Optional[str], Optional[str]]:
    if not isinstance(data, dict):
        return None, None
    err = data.get("error")
    if isinstance(err, dict):
        return (str(err.get("code") or err.get("type") or "") or None,
                str(err.get("message") or err.get("msg") or "") or None)
    return None, str(err) if err else None


class GatewayDriver(Driver):
    """通过加密通道使用 Muse。每个任务建立自己的通道，用完即关。"""

    name = "gateway"

    def __init__(self, *, base: str = U.SITE, gateway_url: str = U.GATEWAY_URL,
                 sleep=time.sleep, clock=time.monotonic, timeouts: Optional[dict] = None):
        self.base = base.rstrip("/")
        self.gateway_url = gateway_url
        self._sleep = sleep
        self._clock = clock
        self.timeouts = dict(TIMEOUTS, **(timeouts or {}))
        self._lock = threading.Lock()
        self._auth_fails: dict[str, int] = {}

    # ── 失败归类 ──

    def _auth_failed(self, email: str, status: Optional[int], where: str):
        """连续两次认证失败才算会话失效；单次按技术性失败处理。"""
        with self._lock:
            n = self._auth_fails.get(email, 0) + 1
            self._auth_fails[email] = n
        if n >= 2:
            return errors.MuseSignalError(U.SIGNAL_LOGIN, f"Muse 要求重新登录（HTTP {status}，{where}）", status)
        return errors.UpstreamError(f"Muse 暂时拒绝了认证（HTTP {status}，{where}）", "AUTH_ONCE")

    def _auth_ok(self, email: str) -> None:
        with self._lock:
            self._auth_fails.pop(email, None)

    def _check_status(self, email: str, status: Optional[int], data) -> None:
        """读取历史、会话列表等请求的应答：识别风控信号。"""
        if status is None:
            raise errors.UpstreamError("Muse 没有在限定时间内应答", "HTTP_STREAM_LOST")
        if status == 200:
            self._auth_ok(email)
            return
        code, message = _error_of(data)
        signal = S.classify_signal(status, code, message)
        if signal == U.SIGNAL_LOGIN:
            raise self._auth_failed(email, status, "读取数据")
        if signal:
            raise errors.MuseSignalError(signal, message or code or f"HTTP {status}", status)
        raise errors.UpstreamError(f"Muse 返回 HTTP {status}: {message or code or ''}".strip(), "UPSTREAM_ERROR")

    def _connect_error(self, email: str, err: GatewayError):
        if err.step in ("token", "session") and err.status in _AUTH_STATUS:
            return self._auth_failed(email, err.status, "建立连接")
        return errors.UpstreamError(f"连接 Muse 失败（{err.step or err.reason}）: {err}", "HTTP_CONNECT_FAILED")

    @staticmethod
    def _gateway_error(err: GatewayError) -> errors.UpstreamError:
        return errors.UpstreamError(f"通道中断（{err.reason}）: {err}", _GATEWAY_CLASS.get(err.reason, "UPSTREAM_ERROR"))

    @staticmethod
    def _upload_error(err: UploadError) -> Exception:
        signal = S.classify_signal(err.status, None, str(err))
        if signal and signal != U.SIGNAL_LOGIN:
            return errors.MuseSignalError(signal, str(err), err.status)
        if err.status is not None and 400 <= err.status < 500:
            return errors.UpstreamError(f"Muse 不接受这个附件: {err}", "PROVIDER_ERROR")
        return errors.UpstreamError(f"附件上传失败: {err}", "HTTP_STREAM_LOST")

    @staticmethod
    def _check_cancel(cancel: threading.Event) -> None:
        if cancel is not None and cancel.is_set():
            raise errors.JobCancelled()

    # ── 主流程 ──

    def run_turn(self, account: dict, req: TurnRequest, cancel: threading.Event,
                 on_delta: Optional[Callable[[str], None]] = None) -> TurnResult:
        email = account.get("email") or ""
        session = open_account_session(account, base=self.base,
                                       impersonate=account.get("impersonate") or "chrome142")
        env = CurlEnv(session, base=self.base, open_timeout=U.SOCKET_OPEN_TIMEOUT_S)
        client = GatewayClient(env, gateway_url=self.gateway_url, sleep=self._sleep, clock=self._clock)
        try:
            try:
                client.connect()
            except GatewayError as err:
                raise self._connect_error(email, err) from err
            self._auth_ok(email)
            self._check_cancel(cancel)

            baseline = None
            sid = req.conversation_id or str(uuid.uuid4())
            if req.conversation_id:
                status, data, _reset = client.history(sid)
                self._check_status(email, status, data)
                hist = E.normalise_history(data)
                if hist is None:
                    raise errors.UpstreamError("读取对话历史失败：数据格式不符", "HTTP_PROTOCOL_MISMATCH")
                baseline = hist["user_msgs"]

            items = self._build_items(client, req, cancel)
            stream = client.send_chat(sid, items)
            st = client.wait(stream, ACK_WAIT_S, True)
            ack = E.normalise_ack(st.last) if st is not None else None
            status = st.status if st is not None else None
            client.forget(stream)
            if st is None or not st.done:
                raise errors.UpstreamError("发送后没有收到 Muse 的确认", "HTTP_STREAM_LOST")
            if status == 200 and ack and ack.get("ok") is not False and not ack.get("error"):
                self._auth_ok(email)
                if ack.get("session_id") and ack["session_id"] != sid:
                    sid = ack["session_id"]
            else:
                err = (ack or {}).get("error") or {}
                code, message = err.get("code"), err.get("message")
                signal = S.classify_signal(status, code, message)
                if signal == U.SIGNAL_LOGIN:
                    raise self._auth_failed(email, status, "发送消息")
                if signal:
                    raise errors.MuseSignalError(signal, message or code or f"HTTP {status}", status)
                raise errors.UpstreamError(f"Muse 拒绝了这次发送: {message or code or status}", "PROVIDER_ERROR")

            sub = client.subscribe(sid)
            try:
                turn, files = self._follow(client, email, sid, baseline, req, cancel, on_delta)
            finally:
                client.forget(sub)
            result_files = self._collect(client, req, turn, files, cancel)
            assistant = turn.get("assistant") or {}
            return TurnResult(text=assistant.get("text") or "", files=result_files,
                              conversation_id=sid, status=turn.get("status") or "")
        except GatewayError as err:
            raise self._gateway_error(err) from err
        finally:
            client.close()
            session.close()

    def _build_items(self, client: GatewayClient, req: TurnRequest, cancel: threading.Event) -> list[dict]:
        """把文字和附件组装成 Muse 的消息内容。小文件直接内嵌，大文件先传到工作区。"""
        items: list[dict] = []
        for img in req.images:
            if len(img.data) > U.INLINE_DOC_MAX_BYTES:
                raise errors.UpstreamError("图片超过直连通道可发送的大小", "INPUT_TOO_LARGE")
            items.append({"type": "image", "mime_type": img.mime or "image/png",
                          "data_base64": base64.b64encode(img.data).decode("ascii"), "filename": img.filename})
        for f in req.files:
            if len(f.data) <= U.INLINE_DOC_MAX_BYTES:
                items.append({"type": "file", "mime_type": f.mime or "application/octet-stream",
                              "data_base64": base64.b64encode(f.data).decode("ascii"), "filename": f.filename})
                continue
            self._check_cancel(cancel)
            try:
                path = client.upload_file(f.data, f.filename)
            except UploadError as err:
                raise self._upload_error(err) from err
            items.append({"type": "file_ref", "mime_type": f.mime or "application/octet-stream",
                          "path": path, "filename": f.filename})
        items.append({"type": "text", "text": (req.text or "")[:TEXT_MAX]})
        return items

    def _session_state(self, client: GatewayClient, email: str, sid: str) -> Optional[dict]:
        status, data, _reset = client.sessions(U.SESSION_LIST_LIMIT)
        self._check_status(email, status, data)
        items = E.normalise_session_list(data) or []
        for item in items:
            if item["id"] == sid:
                return item
        return None

    def _follow(self, client: GatewayClient, email: str, sid: str, baseline: Optional[int],
                req: TurnRequest, cancel: threading.Event,
                on_delta: Optional[Callable[[str], None]]) -> tuple[dict, list[dict]]:
        """跟踪这一轮直到结束：订阅事件里出现的文件 + 对话历史里的回答与状态。"""
        timeout = self.timeouts.get(req.kind, TIMEOUTS["chat"])
        start = self._clock()
        completed = False
        event_files: list[dict] = []
        cursor = 0
        last_done: Optional[tuple[float, object]] = None
        media_wait_since: Optional[float] = None
        session_mark: Optional[tuple[float, tuple]] = None
        session_checked = float("-inf")
        sent_len = 0
        turn: Optional[dict] = None
        files: list[dict] = []

        while self._clock() - start < timeout:
            self._check_cancel(cancel)
            events, cursor, _dropped = client.drain(cursor)
            client.trim(cursor)
            for ev in events:
                n = E.normalise_event(ev["rec"], ev["at"])
                if n["kind"] == "status" and n.get("status") in E.TERMINAL_STATUS:
                    completed = True
                elif n["kind"] == "files":
                    event_files = merge_files(event_files, n.get("files") or [])
                elif n["kind"] == "error":
                    err = n.get("error") or {}
                    signal = S.classify_signal(None, err.get("code"), err.get("message"))
                    if signal == U.SIGNAL_LOGIN:
                        raise self._auth_failed(email, None, "接收事件")
                    if signal:
                        raise errors.MuseSignalError(signal, err.get("message") or err.get("code") or "", None)
                    raise errors.UpstreamError(f"Muse 报告错误: {err.get('message') or err.get('code')}", "PROVIDER_ERROR")

            status, data, _reset = client.history(sid)
            if status is None:
                self._sleep(POLL_S)
                continue
            self._check_status(email, status, data)
            hist = E.normalise_history(data)
            if hist:
                kind, found = match_turn(hist, req.text, baseline)
                if kind == "ambiguous":
                    raise errors.UpstreamError("对话里出现了与本次发送不一致的消息", "AMBIGUOUS_SUBMIT")
                turn = found
            files = merge_files((turn or {}).get("files") or [], event_files)
            looks_done = bool(turn) and E.turn_looks_done(turn)
            assistant = (turn or {}).get("assistant") or {}
            text = assistant.get("text") or ""

            if req.stream and on_delta and turn:
                if len(text) >= sent_len:
                    if len(text) > sent_len:
                        on_delta(text[sent_len:])
                else:
                    on_delta("\n" + text)      # 回答被改写：补发当前全文
                sent_len = len(text)

            session_done = False
            if turn and not looks_done and (files or text) and self._clock() - session_checked >= STABLE_GAP_S:
                session_checked = self._clock()
                state = self._session_state(client, email, sid)
                sig = (len(files), assistant.get("updated_at_ms"), len(text))
                if not E.session_says_done(state, turn, len(files)):
                    session_mark = None
                elif session_mark and session_mark[1] == sig and self._clock() - session_mark[0] >= STABLE_GAP_S:
                    session_done = True
                elif not session_mark or session_mark[1] != sig:
                    session_mark = (self._clock(), sig)

            if turn and (looks_done or session_done):
                updated = assistant.get("updated_at_ms")
                done = (session_done or completed
                        or (turn.get("status") in E.TERMINAL_STATUS)
                        or bool(last_done and last_done[1] == updated
                                and self._clock() - last_done[0] >= STABLE_GAP_S))
                if done:
                    if (req.kind == "chat" or wanted_media(req.kind, files)
                            or turn.get("status") == "failed"):
                        return turn, files
                    if media_wait_since is None:
                        media_wait_since = self._clock()
                    elif self._clock() - media_wait_since >= MEDIA_GRACE_S:
                        return turn, files
                if not done or not last_done or last_done[1] != updated:
                    last_done = (self._clock(), updated)
                self._sleep(STABLE_GAP_S)
                continue
            self._sleep(POLL_S)

        self._check_cancel(cancel)
        raise errors.UpstreamError(f"等待 Muse 完成超时（{int(timeout)} 秒）", "TIMEOUT")

    def _collect(self, client: GatewayClient, req: TurnRequest, turn: dict, files: list[dict],
                 cancel: threading.Event) -> list[dict]:
        """下载结果文件；没有文件时说明原因。"""
        if req.kind == "chat":
            return []
        wanted = wanted_media(req.kind, files)[:MAX_OUTPUTS]
        text = ((turn.get("assistant") or {}).get("text") or "")
        if not wanted:
            cls = classify_reply(text)
            if cls == "quota":
                raise errors.MuseSignalError(U.SIGNAL_QUOTA, "Muse 报告额度已用完", None)
            if cls == "refused":
                raise errors.UpstreamError(text[:300] or "Muse 拒绝了这次请求", "CONTENT_REFUSED")
            if cls == "provider_error" or turn.get("status") == "failed":
                raise errors.UpstreamError("Muse 出现技术故障，没有生成文件"
                                           + (f": {text[:160]}" if text else ""), "PROVIDER_ERROR")
            raise errors.UpstreamError("Muse 没有返回任何文件", "NO_OUTPUT")
        out: list[dict] = []
        for f in wanted:
            self._check_cancel(cancel)
            got = client.fetch_file(f["path"], U.FILE_TOTAL_TIMEOUT_S, FILE_MAX_BYTES)
            if got["status"] != 200 or not got["data"]:
                continue
            name = f.get("name") or f["path"].rsplit("/", 1)[-1]
            out.append({"name": name, "mime": got["content_type"] or f.get("mime") or "application/octet-stream",
                        "bytes": got["data"]})
        if not out:
            raise errors.UpstreamError("结果文件下载失败", "HTTP_FETCH_FAILED")
        return out
