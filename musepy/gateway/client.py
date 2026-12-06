"""Muse 通道客户端：取连接令牌，建立加密连接，然后在连接里收发请求。

连接顺序：读取会话 → 按需唤醒工作区 → 取连接令牌 → 建立加密连接 → 握手。
之后所有请求都封装在连接里传输，每个请求是一个独立的数据流。

连接令牌只在本对象内部使用，任何方法都不返回它。

移植自 Muse4AI（MIT License, Copyright (c) 2026 Andrew Babo）desktop/src/shared/gateway/client.ts。
"""

from __future__ import annotations

import base64
import codecs
import json
import re
import threading
import time
import uuid
from urllib.parse import urlencode, urlsplit

from . import upstream as U
from .events import normalise_ack
from .noise import HandshakeError, Transport, initiator_handshake, random_bytes
from .proto import (ProtoError, decode_fields, field_bytes, field_string, field_varint,
                    get_bytes, get_str, num)
from .transport import SocketClosed, SocketError

PLAIN_LIMIT = 64 * 1024 * 1024


class GatewayError(Exception):
    """连接或传输失败。reason 取值：connect_failed | stream_lost | protocol_mismatch | fetch_failed。"""

    def __init__(self, message: str, reason: str, step: str | None = None, status: int | None = None):
        super().__init__(message)
        self.reason = reason
        self.step = step          # 连接失败时停在：session | wake | token | socket | handshake | challenge
        self.status = status


class UploadError(Exception):
    """附件上传失败。step：write | size | rename | delete；status 为 Muse 的应答状态码。"""

    def __init__(self, message: str, step: str, status: int | None):
        super().__init__(message)
        self.step = step
        self.status = status


def _dumps(obj) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


class _Stream:
    __slots__ = ("id", "kind", "status", "headers", "body", "nbytes", "done", "reset",
                 "buf", "decoder", "last", "t0", "t_end", "limit")

    def __init__(self, sid: int, kind: str, limit: int, now: float):
        self.id = sid
        self.kind = kind
        self.status: int | None = None
        self.headers: list[tuple[str, str]] = []
        self.body: list[bytes] = []
        self.nbytes = 0
        self.done = False
        self.reset: dict | None = None
        self.buf = ""
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.last: dict | None = None
        self.t0 = now
        self.t_end: float | None = None
        self.limit = limit

    def header(self, name: str) -> str | None:
        for k, v in self.headers:
            if k.lower() == name:
                return v
        return None


class GatewayClient:
    """一个账号的一条通道。不是进程级的单例：每个账号各建一个。"""

    def __init__(self, env, *, gateway_url: str = U.GATEWAY_URL, clock=time.monotonic,
                 sleep=time.sleep):
        self._env = env
        self._gateway_url = gateway_url
        self._clock = clock
        self._sleep = sleep
        self._cond = threading.Condition()
        self._send_lock = threading.Lock()
        self._sock = None
        self._tx: Transport | None = None
        self._rx_thread: threading.Thread | None = None
        self._next_stream = 1
        self._streams: dict[int, _Stream] = {}
        self._assembling: dict[int, dict] = {}
        self._events: list[dict] = []
        self._base = 0
        self._dropped = 0
        self._upload_seq = 0
        self.errors: list[str] = []
        self.opened_at: float | None = None
        self.closed: dict | None = None

    # ── 状态 ──

    def is_open(self) -> bool:
        return self._sock is not None and self._tx is not None

    def state(self) -> dict:
        with self._cond:
            return {
                "open": self.is_open(),
                "opened_at": self.opened_at,
                "closed": self.closed,
                "errors": len(self.errors),
                "streams": len(self._streams),
            }

    def _note_error(self, err: Exception) -> None:
        self.errors.append(f"{type(err).__name__}: {err}"[:200])
        if len(self.errors) > 20:
            del self.errors[:len(self.errors) - 20]

    # ── 连接 ──

    def connect(self) -> dict:
        """建立连接。返回 {vm_state, woke}。连接打不开时先唤醒工作区再试一次。"""
        try:
            return self._connect_once(force_wake=False)
        except GatewayError as err:
            if err.step != "socket":
                raise
            return self._connect_once(force_wake=True)

    def _read_session(self) -> tuple[dict, int]:
        r = self._env.fetch("GET", U.SESSION_PATH + "?vm_state=live", {"x-app-id": U.APP_ID})
        return (r.data if isinstance(r.data, dict) else {}), r.status

    def _wake(self, vm_id: str) -> dict:
        """唤醒工作区并等它报告已运行：定期重发唤醒请求，两次之间查询会话状态。"""
        t0 = self._clock()
        retry = 0
        last_wake = float("-inf")
        info: dict = {}
        headers = {"content-type": "application/json"}
        while self._clock() - t0 < U.VM_WAKE_WAIT_S:
            if self._clock() - last_wake >= U.VM_WAKE_RETRY_S:
                last_wake = self._clock()
                self._env.fetch("POST", U.VM_WAKE_PATH, headers, _dumps({"vm_id": vm_id, "retry_count": retry}))
                retry += 1
            self._sleep(U.VM_WAKE_POLL_S)
            info, _ = self._read_session()
            if U.vm_running(info.get("vm_state")):
                return info
        raise GatewayError("账号的工作区未在限定时间内启动", "connect_failed", step="wake")

    def _connect_once(self, force_wake: bool) -> dict:
        self.close()
        headers = {"content-type": "application/json", "x-app-id": U.APP_ID}
        info, status = self._read_session()
        endpoint = str(U.pick(info, *U.VM_ENDPOINT_KEYS, default="") or "")
        if not endpoint:
            raise GatewayError("Muse 没有为本次会话分配工作区", "connect_failed", step="session", status=status)
        vm = str(U.pick(info, *U.VM_ID_KEYS, default="") or "")
        try:
            host = urlsplit(endpoint).hostname or ""
        except ValueError:
            host = ""
        if not vm and host.endswith(".metaaivm.com"):
            vm = host.split(".")[0]
        woke = False
        if force_wake or not U.vm_running(info.get("vm_state")):
            if not vm:
                raise GatewayError("Muse 没有为本次会话分配工作区", "connect_failed", step="session", status=status)
            info = {**info, **self._wake(vm)}
            woke = True

        tok = self._env.fetch("POST", U.TOKEN_PATH, headers, _dumps({"vmAddress": endpoint, "vmName": vm}))
        token = tok.data.get("token") if isinstance(tok.data, dict) else None
        if not isinstance(token, str) or not token:
            raise GatewayError("取不到 Muse 的连接令牌", "connect_failed", step="token", status=tok.status)
        notary = tok.data.get("notary_token")
        notary = notary if isinstance(notary, str) else ""
        nt = self._env.fetch("POST", U.NOTARY_PATH, headers, _dumps({"vmName": vm}))
        if nt.status == 200 and isinstance(nt.data.get("notaryToken"), str) and nt.data["notaryToken"]:
            notary = nt.data["notaryToken"].strip()

        query = {"vm_id": vm, "auth_token": token, "app_id": U.APP_ID, "request_id": str(uuid.uuid4())}
        if notary:
            query["notary_token"] = notary
        try:
            sock = self._env.open_socket(f"{self._gateway_url}?{urlencode(query)}")
        except Exception as exc:
            raise GatewayError(f"无法建立到 Muse 的连接: {type(exc).__name__}", "connect_failed", step="socket") from exc
        try:
            tx = initiator_handshake(
                exchange=lambda m1: self._handshake_exchange(sock, m1),
                deliver=sock.send,
                payload1=field_bytes(1, random_bytes(32)),
            )
        except HandshakeError as err:
            sock.close()
            step = "challenge" if err.step == "challenge" else "handshake"
            message = "Muse 要求对这条连接做额外验证" if step == "challenge" else "与 Muse 的加密握手失败"
            raise GatewayError(message, "connect_failed", step=step) from err
        except Exception as exc:
            sock.close()
            raise GatewayError("建立加密连接失败", "connect_failed", step="socket") from exc

        with self._cond:
            self._sock, self._tx = sock, tx
            self.opened_at = self._clock()
            self.closed = None
            self._rx_thread = threading.Thread(target=self._receive_loop, args=(sock,), name="muse-gateway-rx", daemon=True)
            self._rx_thread.start()
        vm_state = info.get("vm_state")
        return {"vm_state": vm_state if isinstance(vm_state, str) else None, "woke": woke}

    def _handshake_exchange(self, sock, msg1: bytes) -> bytes:
        """发出握手第一条消息，等第二条。"""
        deadline = time.monotonic() + U.HANDSHAKE_TIMEOUT_S
        sock.send(msg1)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise HandshakeError("handshake timeout", "message2")
            try:
                raw = sock.recv(timeout=min(remaining, 5.0))
            except (SocketClosed, SocketError) as exc:
                raise HandshakeError(f"socket closed: {exc}", "message2") from exc
            if raw is not None:
                return raw

    def close(self) -> None:
        with self._cond:
            sock, self._sock, self._tx = self._sock, None, None
            self._fail_all("closed")
        if sock is not None:
            sock.close()
        thread = self._rx_thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def _fail_all(self, reason: str) -> None:
        for st in self._streams.values():
            if not st.done:
                st.done = True
                st.reset = st.reset or {"code": -1, "reason": reason}
                st.t_end = self._clock()
        self._cond.notify_all()

    # ── 接收 ──

    def _receive_loop(self, sock) -> None:
        while True:
            with self._cond:
                if self._sock is not sock:
                    return
            try:
                raw = sock.recv(timeout=1.0)
            except (SocketClosed, SocketError) as exc:
                with self._cond:
                    if self._sock is sock:
                        self.closed = {"at": self._clock(), "reason": str(exc)[:120]}
                        self._sock, self._tx = None, None
                        self._fail_all("stream closed")
                return
            if raw is None:
                continue
            with self._cond:
                if self._sock is not sock or self._tx is None:
                    return
                try:
                    self._on_transport(raw)
                except Exception as err:
                    self._note_error(err)

    def _on_transport(self, raw: bytes) -> None:
        tx = self._tx
        if tx is None:
            return
        pt = tx.recv.decrypt(b"", raw)
        f = decode_fields(pt)
        cid = num(f, 1, 0)
        idx = num(f, 2, 0)
        total = num(f, 3, 1) or 1
        payload = get_bytes(f, 4) or b""
        whole = payload
        if total != 1:
            if total > U.MAX_CHUNKS or idx >= total:
                raise ProtoError("bad chunk index")
            part = self._assembling.get(cid)
            if part is None:
                part = {"parts": {}, "total": total}
                self._assembling[cid] = part
            part["parts"][idx] = payload
            if len(part["parts"]) < total:
                return
            self._assembling.pop(cid, None)
            whole = b"".join(part["parts"].get(i, b"") for i in range(total))

        sr = decode_fields(whole)
        inner = get_bytes(sr, 1)
        if not inner:
            raise ProtoError("missing frame")
        frame = decode_fields(inner)
        st = self._streams.get(num(frame, 1, 0))
        if st is None:
            return  # 已不再跟踪的数据流
        now = self._clock()
        head, body, rst = get_bytes(frame, 3), get_bytes(frame, 4), get_bytes(frame, 5)
        data: bytes | None = None
        end = False
        if head:
            r = decode_fields(head)
            st.status = num(r, 1, 0)
            st.headers = []
            for h in r.get(2) or []:
                if isinstance(h, bytes):
                    hf = decode_fields(h)
                    st.headers.append((get_str(hf, 1), get_str(hf, 2)))
            data = get_bytes(r, 3)
            end = num(r, 4, 0) == 1
        elif body:
            b = decode_fields(body)
            data = get_bytes(b, 1)
            end = num(b, 2, 0) == 1
        elif rst:
            r = decode_fields(rst)
            st.reset = {"code": num(r, 1, 0), "reason": get_str(r, 2)[:200]}
            st.done = True
            st.t_end = now
            self._cond.notify_all()
            return
        if data:
            if st.kind == "ndjson":
                st.buf += st.decoder.decode(data)
                if len(st.buf) > U.EVENT_LINE_MAX:
                    raise ProtoError("event line too long")
                while "\n" in st.buf:
                    line, st.buf = st.buf.split("\n", 1)
                    if line.strip():
                        self._push_event(st, line, False)
            else:
                st.nbytes += len(data)
                if st.nbytes > st.limit:
                    st.reset = {"code": -2, "reason": "too large"}
                    st.done = True
                else:
                    st.body.append(data)
        if end or st.done:
            if st.kind == "ndjson" and st.buf.strip():
                self._push_event(st, st.buf, True)
            st.buf = ""
            st.done = True
            st.t_end = now
        if st.done or st.status is not None:
            self._cond.notify_all()

    def _push_event(self, st: _Stream, line: str, final: bool) -> None:
        try:
            rec = json.loads(line)
        except ValueError:
            rec = {"raw": line[:300]}
        if not isinstance(rec, dict):
            rec = {"raw": line[:300]}
        # 最后一条记录即确认记录。原实现只记住结尾没有换行符的那一条，
        # 这里每条都记，最后一条是否带换行符都能取到。
        st.last = rec
        self._events.append({"stream": st.id, "at": self._clock(), "rec": rec, "final": final})
        if len(self._events) > U.EVENT_BUFFER_MAX:
            cut = len(self._events) - U.EVENT_BUFFER_MAX
            del self._events[:cut]
            self._base += cut
            self._dropped += cut

    # ── 发送 ──

    def _enqueue(self, plain: bytes) -> None:
        with self._send_lock:
            sock, tx = self._sock, self._tx
            if sock is None or tx is None:
                raise GatewayError("连接已关闭", "stream_lost")
            cid = int.from_bytes(random_bytes(8), "big") & ((1 << 63) - 1)
            total = max(1, -(-len(plain) // U.MAX_FRAME_PAYLOAD))
            for i in range(total):
                part = plain[i * U.MAX_FRAME_PAYLOAD:(i + 1) * U.MAX_FRAME_PAYLOAD]
                frame = concat_chunks(cid, i, total, part)
                sock.send(tx.send.encrypt(b"", frame))

    def request(self, method: str, path: str, body=None, kind: str = "plain",
                limit: int = PLAIN_LIMIT) -> int:
        """在连接里发起一个请求，返回数据流编号。"""
        if not self.is_open():
            raise GatewayError("连接已关闭", "stream_lost")
        with self._cond:
            sid = self._next_stream
            self._next_stream += 1
            self._streams[sid] = _Stream(sid, kind, limit, self._clock())
        headers = [["x-app-id", U.APP_ID], ["accept-encoding", "identity"]]
        data = _dumps(body).encode("utf-8") if body is not None else b""
        if data:
            headers.append(["content-type", "application/json"])
        app = field_string(1, method.upper()) + field_string(2, path)
        for k, v in headers:
            app += field_bytes(3, field_string(1, k) + field_string(2, v))
        if data:
            app += field_bytes(4, data)
        app += field_varint(5, 1)
        try:
            self._enqueue(field_varint(1, 0) + field_bytes(2, field_varint(1, sid) + field_bytes(2, app)))
        except Exception:
            with self._cond:
                self._streams.pop(sid, None)
            raise
        return sid

    def wait(self, sid: int, timeout_s: float, need_done: bool = True) -> _Stream | None:
        """等数据流结束（或收到响应头），最多等 timeout_s 秒。"""
        deadline = time.monotonic() + timeout_s
        with self._cond:
            st = self._streams.get(sid)
            if st is None:
                return None

            def ready() -> bool:
                return st.done if need_done else (st.status is not None or st.done)

            while not ready():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._cond.wait(remaining)
            return st

    def forget(self, sid: int) -> None:
        with self._cond:
            self._streams.pop(sid, None)

    def stream_info(self, sid: int) -> dict | None:
        with self._cond:
            st = self._streams.get(sid)
            if st is None:
                return None
            return {"done": st.done, "status": st.status, "reset": st.reset, "last": st.last,
                    "ack": normalise_ack(st.last)}

    def json(self, method: str, path: str, body=None, timeout_s: float = U.JSON_TIMEOUT_S
             ) -> tuple[int | None, object, dict | None]:
        """发一个请求并等完整应答。超时或中断时 status 为 None。"""
        sid = self.request(method, path, body)
        st = self.wait(sid, timeout_s, True)
        self.forget(sid)
        if st is None or not st.done:
            return None, None, {"code": -3, "reason": "timeout"}
        text = b"".join(st.body).decode("utf-8", errors="replace")
        try:
            data = json.loads(text) if text else None
        except ValueError:
            data = {"raw": text[:300]}
        return st.status, data, st.reset

    # ── 对话 ──

    def subscribe(self, session_id: str, after_stream_seq: int = 0) -> int:
        body = {"after_stream_seq": after_stream_seq, "after_chat_event_seq": 0,
                "capabilities": list(U.CHAT_CAPABILITIES), "session_id": session_id}
        return self.request("POST", "/chat/subscribe", body, "ndjson")

    def send_chat(self, session_id: str, items: list[dict], node_id: str = U.NODE_ID) -> int:
        """发送一轮对话。session_id 为新编号时表示新建对话。返回的数据流以确认记录结束。"""
        body = {"items": items, "node_id": node_id, "capabilities": list(U.CHAT_CAPABILITIES),
                "session_id": session_id, "timezone": "UTC"}
        return self.request("POST", "/chat/stream", body, "ndjson")

    def history(self, session_id: str, limit: int = U.HISTORY_LIMIT, timeout_s: float = U.JSON_TIMEOUT_S
                ) -> tuple[int | None, object, dict | None]:
        from urllib.parse import quote
        path = f"/chat/history?session_id={quote(session_id, safe='')}&limit={max(1, min(500, int(limit)))}"
        return self.json("GET", path, None, timeout_s)

    def sessions(self, limit: int = U.SESSION_LIST_LIMIT, timeout_s: float = U.JSON_TIMEOUT_S
                 ) -> tuple[int | None, object, dict | None]:
        return self.json("GET", f"/api/session/list?limit={max(1, min(200, int(limit)))}", None, timeout_s)

    def drain(self, cursor: int, max_events: int = 2000) -> tuple[list[dict], int, int]:
        """读取从 cursor 起的事件，返回 (事件列表, 下一个 cursor, 丢弃数量)。"""
        with self._cond:
            start = max(cursor, self._base)
            events = self._events[start - self._base:start - self._base + max_events]
            return list(events), start + len(events), max(0, self._base - cursor)

    def trim(self, cursor: int) -> None:
        with self._cond:
            n = min(len(self._events), cursor - self._base)
            if n > 0:
                del self._events[:n]
                self._base += n

    # ── 文件 ──

    def start_file(self, path: str, limit: int = PLAIN_LIMIT) -> int:
        return self.request("GET", f"/fs/raw{path}", None, "plain", limit)

    def file_head(self, sid: int, timeout_s: float = U.FILE_HEAD_TIMEOUT_S) -> dict:
        st = self.wait(sid, timeout_s, need_done=False)
        if st is None or st.status is None:
            return {"status": None, "content_type": None, "length": None,
                    "reset": (st.reset if st else None) or {"code": -3, "reason": "timeout"}}
        length = st.header("content-length")
        try:
            n = int(length) if length is not None else None
        except ValueError:
            n = None
        return {"status": st.status, "content_type": st.header("content-type"), "length": n, "reset": st.reset}

    def take_file(self, sid: int, max_bytes: int, timeout_s: float = U.FILE_PIECE_WAIT_S) -> dict:
        """取走最多 max_bytes 字节的下载内容。返回 {data, done, reset, timed_out}。"""
        deadline = time.monotonic() + timeout_s
        with self._cond:
            st = self._streams.get(sid)
            if st is None:
                return {"data": b"", "done": True, "reset": {"code": -4, "reason": "unknown stream"}, "timed_out": False}
            while not st.body and not st.done:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._cond.wait(remaining)
            out = b""
            while st.body and len(out) < max_bytes:
                head = st.body[0]
                room = max_bytes - len(out)
                if len(head) <= room:
                    out += head
                    st.body.pop(0)
                else:
                    out += head[:room]
                    st.body[0] = head[room:]
            done = st.done and not st.body
            return {"data": out, "done": done, "reset": st.reset if done else None,
                    "timed_out": not out and not st.done}

    def fetch_file(self, path: str, timeout_s: float = U.FILE_TOTAL_TIMEOUT_S,
                   limit: int = PLAIN_LIMIT) -> dict:
        """下载一个完整文件。"""
        sid = self.start_file(path, limit)
        st = self.wait(sid, timeout_s, True)
        self.forget(sid)
        if st is None:
            return {"status": None, "content_type": None, "data": b"", "reset": {"code": -3, "reason": "timeout"}}
        return {"status": st.status, "content_type": st.header("content-type"),
                "data": b"".join(st.body), "reset": st.reset}

    # ── 上传 ──

    def fs(self, op: str, body: dict, timeout_s: float = 120.0) -> dict:
        """工作区文件操作：write | stat | rename | delete。应答不含文件内容。"""
        if op not in ("write", "stat", "rename", "delete") or not fs_body_allowed(op, body):
            return {"status": None, "ok": False, "size": None, "kind": None, "error": "refused"}
        status, data, reset = self.json("POST", f"/fs/{op}", body, timeout_s)
        reply = normalise_fs_reply(status, data)
        if reset and reset.get("reason") == "timeout":
            reply["error"] = "timeout"
        return reply

    def upload_file(self, data: bytes, filename: str) -> str:
        """把文件分段写入工作区，核对大小后改成正式文件名，返回工作区路径。"""
        self._upload_seq += 1
        target = upload_target(filename, self._upload_seq, uuid.uuid4().hex[:4], str(uuid.uuid4()))
        total = len(data)
        pieces = max(1, -(-total // U.UPLOAD_CHUNK_BYTES))
        try:
            for i in range(pieces):
                piece = data[i * U.UPLOAD_CHUNK_BYTES:(i + 1) * U.UPLOAD_CHUNK_BYTES]
                r = self.fs("write", {"path": target["part"],
                                      "data_base64": base64.b64encode(piece).decode("ascii"),
                                      "overwrite": i == 0, "append": i != 0, "create_parent": i == 0})
                if not r["ok"]:
                    raise UploadError(f"Muse 未接收文件的第 {i + 1}/{pieces} 段"
                                      + (f": {r['error']}" if r.get("error") else ""), "write", r["status"])
            st = self.fs("stat", {"path": target["part"]})
            if not st["ok"] or st["kind"] != "file" or st["size"] != total:
                raise UploadError(f"Muse 上的文件大小不符 ({st['size']}/{total})", "size", st["status"])
            rn = self.fs("rename", {"source": target["part"], "destination": target["final"],
                                    "create_parent": True, "overwrite": True})
            if not rn["ok"]:
                raise UploadError("Muse 未能完成文件改名" + (f": {rn['error']}" if rn.get("error") else ""),
                                  "rename", rn["status"])
            return target["final"]
        except Exception:
            try:
                self.fs("delete", {"path": target["part"], "recursive": False})
            except Exception:
                pass
            raise

    # ── 自检 ──

    def probe(self) -> dict:
        """只读自检：连接并读取一页会话列表，不发送任何消息。"""
        try:
            if not self.is_open():
                self.connect()
            status, _data, reset = self.sessions(1)
            ok = status == 200
            return {"ok": ok, "status": status, "step": None if ok else "list",
                    "message": "" if ok else f"HTTP {status if status is not None else (reset or {}).get('reason', 'timeout')}"}
        except GatewayError as err:
            return {"ok": False, "status": err.status, "step": err.step, "message": str(err)[:300]}


# ── 帧与工作区路径的工具函数 ──


def concat_chunks(cid: int, idx: int, total: int, part: bytes) -> bytes:
    return field_varint(1, cid) + field_varint(2, idx) + field_varint(3, total) + field_bytes(4, part)


_UPLOAD_LEAF = re.compile(r"^[A-Za-z0-9._-]{1,200}$")


def is_upload_path(p) -> bool:
    """只接受上传目录下、文件名规范的相对路径。"""
    if not isinstance(p, str) or not p.startswith(U.UPLOAD_DIR) or len(p) > 300:
        return False
    leaf = p[len(U.UPLOAD_DIR):]
    return bool(_UPLOAD_LEAF.match(leaf)) and leaf not in (".", "..") and ".." not in leaf


def fs_body_allowed(op, body) -> bool:
    if op not in ("write", "stat", "rename", "delete") or not isinstance(body, dict):
        return False
    if op == "rename":
        return is_upload_path(body.get("source")) and is_upload_path(body.get("destination"))
    return is_upload_path(body.get("path"))


def upload_target(filename: str, seq: int, rand4: str, uid: str) -> dict:
    """按 Muse 自己的命名规则生成正式文件名和临时文件名。"""
    dot = filename.rfind(".")
    stem_raw = filename[:dot] if dot > 0 else filename
    ext_raw = filename[dot:] if dot > 0 else ""
    stem = re.sub(r"[^a-zA-Z0-9._-]", "_", stem_raw)
    stem = re.sub(r"\.{2,}", "_", stem)[:120] or "file"
    stem = re.sub(r"^\.+", "_", stem)
    ext = re.sub(r"[^a-zA-Z0-9.]", "_", ext_raw)
    ext = re.sub(r"\.{2,}", ".", ext)[:16]
    tag = re.sub(r"[^a-z0-9]", "", rand4, flags=re.I)[:8] or "0000"
    part_uid = re.sub(r"[^a-f0-9-]", "", uid, flags=re.I)
    return {"final": f"{U.UPLOAD_DIR}{stem}_{seq}_{tag}{ext}", "part": f"{U.UPLOAD_DIR}.upload-{part_uid}.part"}


def normalise_fs_reply(status: int | None, data) -> dict:
    d = data if isinstance(data, dict) else {}
    res = d.get("result") if isinstance(d.get("result"), dict) else {}
    err = d.get("error") if isinstance(d.get("error"), dict) else None
    ok = status == 200 and d.get("ok") is True
    if err:
        error = f"{err.get('code', '')} {err.get('message', '')}".strip()[:200] or None
    elif ok:
        error = None
    else:
        error = "timeout" if status is None else f"HTTP {status}"
    size = res.get("size")
    kind = res.get("kind")
    return {
        "status": status,
        "ok": ok,
        "size": size if isinstance(size, (int, float)) and not isinstance(size, bool) else None,
        "kind": kind[:40] if isinstance(kind, str) else None,
        "error": error,
    }
