"""本机模拟的 Muse 通道网关，只用于离线测试。

它在一条本机 WebSocket 连接上完成三件事：
  1. 应答加密握手的另一半
  2. 解开通道里的请求（方法、路径、请求头、正文）
  3. 按路径回应：对话、订阅、历史、会话列表、文件下载、工作区文件操作

通过构造参数控制场景：
  challenge=True   在握手时要求额外验证
  文本里含 REFUSE  发送消息时返回 429（额度用尽）
  files            可下载的文件，路径 -> 内容
"""

from __future__ import annotations

import base64
import hashlib
import json
import socket
import struct
import threading
import time
from urllib.parse import parse_qs, unquote, urlsplit

from musepy.gateway import proto
from musepy.gateway.noise import responder_handshake

_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _ws_frame(payload: bytes, opcode: int = 2) -> bytes:
    n = len(payload)
    head = bytes([0x80 | opcode])
    if n < 126:
        head += bytes([n])
    elif n < 65536:
        head += bytes([126]) + struct.pack("!H", n)
    else:
        head += bytes([127]) + struct.pack("!Q", n)
    return head + payload


def _read_exact(conn, n: int) -> bytes:
    out = b""
    while len(out) < n:
        chunk = conn.recv(n - len(out))
        if not chunk:
            raise ConnectionError("closed")
        out += chunk
    return out


def _read_frame(conn) -> tuple[bool, int, bytes]:
    b1, b2 = _read_exact(conn, 2)
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    n = b2 & 0x7F
    if n == 126:
        n = struct.unpack("!H", _read_exact(conn, 2))[0]
    elif n == 127:
        n = struct.unpack("!Q", _read_exact(conn, 8))[0]
    mask = _read_exact(conn, 4) if masked else b""
    payload = _read_exact(conn, n) if n else b""
    if masked:
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return fin, opcode, payload


class _Conn:
    """一条连接上的全部状态。"""

    def __init__(self, gw, conn: socket.socket):
        self.gw = gw
        self.conn = conn
        self.tx = None
        self.cid = 0
        self.chunks: dict[int, dict] = {}

    # ── 原始收发 ──

    def send_raw(self, data: bytes) -> None:
        with self.gw.lock:
            self.conn.sendall(_ws_frame(data))

    def recv_message(self) -> bytes:
        """收一条完整消息，自动应答 ping。连接关闭返回 None。"""
        buf = b""
        while True:
            fin, opcode, payload = _read_frame(self.conn)
            if opcode == 8:
                try:
                    self.conn.sendall(_ws_frame(struct.pack("!H", 1000), 8))
                except OSError:
                    pass
                return None
            if opcode == 9:
                self.conn.sendall(_ws_frame(payload, 10))
                continue
            if opcode in (2, 1, 0):
                buf += payload
                if fin:
                    return buf

    # ── 通道层 ──

    def send_stream(self, sid: int, frame: bytes) -> None:
        """把一帧（可含分片）加密后发出。整条消息对半拆成两片，用来检验分片重组。"""
        whole = proto.field_bytes(1, frame)
        half = max(1, len(whole) // 2)
        parts = [whole[:half], whole[half:]] if whole else [whole]
        total = len(parts)
        self.cid += 1
        for i, part in enumerate(parts):
            outer = proto.field_varint(1, self.cid) + proto.field_varint(2, i) \
                + proto.field_varint(3, total) + proto.field_bytes(4, part)
            self.send_raw(self.tx.send.encrypt(b"", outer))

    def respond_json(self, sid: int, status: int, data, headers=()) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        head = proto.field_varint(1, status)
        for k, v in headers:
            head += proto.field_bytes(2, proto.field_string(1, k) + proto.field_string(2, v))
        head += proto.field_bytes(2, proto.field_string(1, "content-type") + proto.field_string(2, "application/json"))
        head += proto.field_bytes(3, body) + proto.field_varint(4, 1)
        self.send_stream(sid, proto.field_varint(1, sid) + proto.field_bytes(3, head))

    def respond_raw(self, sid: int, status: int, data: bytes, content_type: str) -> None:
        head = proto.field_varint(1, status)
        head += proto.field_bytes(2, proto.field_string(1, "content-type") + proto.field_string(2, content_type))
        head += proto.field_bytes(2, proto.field_string(1, "content-length") + proto.field_string(2, str(len(data))))
        # 响应头与正文分开发送，正文再拆成两段，检验逐段接收
        self.send_stream(sid, proto.field_varint(1, sid) + proto.field_bytes(3, head))
        cut = len(data) // 2
        pieces = [data[:cut], data[cut:]] if data else [b""]
        for i, piece in enumerate(pieces):
            body = proto.field_bytes(1, piece)
            if i == len(pieces) - 1:
                body += proto.field_varint(2, 1)
            self.send_stream(sid, proto.field_varint(1, sid) + proto.field_bytes(4, body))

    def respond_reset(self, sid: int, code: int, reason: str) -> None:
        rst = proto.field_varint(1, code) + proto.field_string(2, reason)
        self.send_stream(sid, proto.field_varint(1, sid) + proto.field_bytes(5, rst))

    def respond_ndjson(self, sid: int, records: list[dict], hold_open: bool = False, status: int = 200) -> None:
        head = proto.field_varint(1, status)
        self.send_stream(sid, proto.field_varint(1, sid) + proto.field_bytes(3, head))
        for i, rec in enumerate(records):
            body = proto.field_bytes(1, (json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8"))
            if i == len(records) - 1 and not hold_open:
                body += proto.field_varint(2, 1)
            self.send_stream(sid, proto.field_varint(1, sid) + proto.field_bytes(4, body))

    # ── 请求处理 ──

    def on_message(self, raw: bytes) -> None:
        f = proto.decode_fields(self.tx.recv.decrypt(b"", raw))
        cid, idx, total = proto.num(f, 1, 0), proto.num(f, 2, 0), proto.num(f, 3, 1) or 1
        payload = proto.get_bytes(f, 4) or b""
        if total != 1:
            part = self.chunks.setdefault(cid, {"parts": {}, "total": total})
            part["parts"][idx] = payload
            if len(part["parts"]) < total:
                return
            self.chunks.pop(cid, None)
            payload = b"".join(part["parts"].get(i, b"") for i in range(total))
        # 请求帧：外层第 2 个字段是 {数据流编号, 请求内容}（应答帧则放在第 1 个字段）
        inner = proto.get_bytes(proto.decode_fields(payload), 2)
        if not inner:
            return
        frame = proto.decode_fields(inner)
        sid = proto.num(frame, 1, 0)
        app = proto.decode_fields(proto.get_bytes(frame, 2) or b"")
        method = proto.get_str(app, 1)
        path = proto.get_str(app, 2)
        headers = {}
        for h in app.get(3) or []:
            if isinstance(h, bytes):
                hf = proto.decode_fields(h)
                headers[proto.get_str(hf, 1).lower()] = proto.get_str(hf, 2)
        body_raw = proto.get_bytes(app, 4)
        self.gw.record(method, path, headers, body_raw)
        self.route(sid, method, path, body_raw or b"")

    def route(self, sid: int, method: str, path: str, body_raw: bytes) -> None:
        gw = self.gw
        parts = urlsplit(path)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        try:
            body = json.loads(body_raw.decode("utf-8")) if body_raw else {}
        except ValueError:
            body = {}
        p = parts.path
        if method == "POST" and p == "/chat/stream":
            sid_muse = str(body.get("session_id") or "")
            text = " ".join(i.get("text", "") for i in body.get("items", []) if isinstance(i, dict))
            with gw.lock:
                gw.turn_text[sid_muse] = text
                gw.sends[sid_muse] = gw.sends.get(sid_muse, 0) + 1
            if "REFUSE" in text:
                return self.respond_ndjson(sid, [
                    {"seq": 1, "ok": False, "session_id": sid_muse,
                     "error": {"code": "rate_limited", "message": "Too many requests"}}], status=429)
            files = []
            want_video = text.startswith("Generate a short video") or text.startswith("Animate the attached image")
            for fpath, content in gw.files.items():
                is_video = fpath.lower().endswith((".mp4", ".webm", ".mov"))
                if want_video and not is_video:
                    continue
                if not want_video and fpath.startswith("workspace/user/media_library/video/"):
                    continue
                files.append({"path": f"sandbox://{fpath}", "mime": "video/mp4" if is_video else "image/png",
                              "byte_len": len(content), "name": fpath.rsplit("/", 1)[-1]})
            return self.respond_ndjson(sid, [
                {"seq": 1, "event": "message.user", "payload": {"session_id": sid_muse}},
                {"seq": 2, "event": "task.status", "payload": {"session_id": sid_muse, "status": "running"}},
                {"seq": 3, "event": "delta.presentation",
                 "payload": {"session_id": sid_muse, "data": {"images": files}}},
                {"seq": 4, "event": "delta.message_done", "payload": {"session_id": sid_muse}},
                {"seq": 5, "ok": True, "session_id": sid_muse, "is_thread": True},
            ])
        if method == "POST" and p == "/chat/subscribe":
            return self.respond_ndjson(sid, [
                {"seq": 1, "event": "task.status", "payload": {"session_id": body.get("session_id"), "status": "running"}},
            ], hold_open=True)
        if method == "GET" and p == "/chat/history":
            t = int(time.time() * 1000)
            # 固定有一轮 "hello"；这个会话每次发送的文字各算一轮
            texts = ["hello"]
            sent = gw.turn_text.get(query.get("session_id") or "")
            if sent and sent != "hello":
                texts += [sent] * gw.sends.get(query.get("session_id") or "", 0)
            events = []
            for n, user_text in enumerate(texts):
                events.append({"event_name": "message.user", "display_text": user_text, "created_at_ms": t + n * 10})
                events.append({"event_name": "message.assistant", "display_text": "hi there",
                               "display_text_ready": True, "display_text_updated_at_ms": t + n * 10 + 5,
                               "status": "completed", "payload": {"status": "completed"}})
                events.append({"event_name": "task.status", "payload": {"status": "completed"}})
            return self.respond_json(sid, 200, {"result": {"chat_events": events}})
        if method == "GET" and p == "/api/session/list":
            return self.respond_json(sid, 200, {"result": {"sessions": [
                {"session_id": "s-1", "status": "completed", "updated_at_ms": int(time.time() * 1000)},
            ]}})
        if method == "GET" and p.startswith("/fs/raw/"):
            key = unquote(p[len("/fs/raw"):]).lstrip("/")
            if key in gw.files:
                kind = "video/mp4" if key.lower().endswith((".mp4", ".webm", ".mov")) else "image/png"
                return self.respond_raw(sid, 200, gw.files[key], kind)
            return self.respond_json(sid, 404, {"error": {"code": "not_found", "message": "no such file"}})
        if method == "POST" and p.startswith("/fs/"):
            return self.fs(sid, p[len("/fs/"):], body)
        return self.respond_json(sid, 404, {"error": {"code": "not_found", "message": p}})

    def fs(self, sid: int, op: str, body: dict) -> None:
        gw = self.gw
        with gw.lock:
            store = gw.uploaded
            if op == "write":
                path = body.get("path", "")
                data = base64.b64decode(body.get("data_base64", ""))
                if body.get("append") and path in store:
                    store[path] += data
                else:
                    store[path] = data
                return self.respond_json(sid, 200, {"ok": True})
            if op == "stat":
                path = body.get("path", "")
                if path not in store:
                    return self.respond_json(sid, 404, {"ok": False, "error": {"code": "not_found", "message": "missing"}})
                return self.respond_json(sid, 200, {"ok": True, "result": {"size": len(store[path]), "kind": "file"}})
            if op == "rename":
                src, dst = body.get("source", ""), body.get("destination", "")
                if src not in store:
                    return self.respond_json(sid, 404, {"ok": False, "error": {"code": "not_found", "message": "missing"}})
                store[dst] = store.pop(src)
                return self.respond_json(sid, 200, {"ok": True})
            if op == "delete":
                store.pop(body.get("path", ""), None)
                return self.respond_json(sid, 200, {"ok": True})
        return self.respond_json(sid, 400, {"ok": False, "error": {"code": "bad_op", "message": op}})


class FakeGateway:
    def __init__(self, *, challenge: bool = False, files: dict | None = None):
        self.challenge = challenge
        self.files = files if files is not None else {
            "workspace/user/media_library/image/out.png": b"\x89PNG-fake-image-bytes" * 40,
            "workspace/user/media_library/video/out.mp4": b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 96,
        }
        self.uploaded: dict[str, bytes] = {}
        self.queries: list[dict] = []
        self.requests: list[dict] = []
        self.turn_text: dict[str, str] = {}      # 每个会话最近一次发送的文字
        self.sends: dict[str, int] = {}          # 每个会话发送过的次数
        self.lock = threading.RLock()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(8)
        self._stop = threading.Event()
        self._thread = None
        self._conns: set[socket.socket] = set()

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self._sock.getsockname()[1]}/v1/noise"

    def record(self, method: str, path: str, headers: dict, body: bytes) -> None:
        with self.lock:
            self.requests.append({"method": method, "path": path, "headers": headers, "body": body})

    def start(self):
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        """停止服务，并断开所有已建立的连接。"""
        self._stop.set()
        with self.lock:
            for conn in self._conns:
                try:
                    conn.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    conn.close()
                except OSError:
                    pass
            self._conns.clear()
        try:
            self._sock.close()
        except OSError:
            pass

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            with self.lock:
                if self._stop.is_set():
                    conn.close()
                    return
                self._conns.add(conn)
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(30)
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                head += chunk
            lines = head.split(b"\r\n\r\n", 1)[0].decode("latin-1").split("\r\n")
            target = lines[0].split(" ")[1]
            headers = {}
            for line in lines[1:]:
                k, _, v = line.partition(":")
                headers[k.strip().lower()] = v.strip()
            accept = base64.b64encode(
                hashlib.sha1((headers.get("sec-websocket-key", "") + _GUID).encode()).digest()).decode()
            conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                          "Connection: Upgrade\r\n"
                          f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode("latin-1"))
            with self.lock:
                self.queries.append({k: v[0] for k, v in parse_qs(urlsplit(target).query).items()})
            conn.settimeout(None)
            link = _Conn(self, conn)
            # 正常情况下握手应答的负载是一个值为 0 的字段；要求额外验证时换成验证结构
            payload2 = (proto.field_varint(1, 1) + proto.field_varint(2, 1) + proto.field_bytes(3, b"c" * 32)
                        if self.challenge else proto.field_varint(1, 0))
            link.tx, _ = responder_handshake(link.recv_message, link.send_raw, payload2)
            while not self._stop.is_set():
                raw = link.recv_message()
                if raw is None:
                    return
                link.on_message(raw)
        except (ConnectionError, OSError, ValueError, struct.error):
            return
