"""本机模拟的 Muse 会话接口，只用于离线测试。

模拟三件事：
  会话接口   按请求带来的 hatch_sess 返回不同结果，并在响应里轮换下发新 Cookie
  唤醒接口   记录唤醒过的工作区，之后会话接口报告它已运行
  令牌接口   供直连通道测试使用

通过 hatch_sess 的取值控制场景：
  good            正常，已分配工作区且已运行
  sleepy          已分配工作区但未运行，收到唤醒请求后变为已运行
  pending         会话有效但未分配工作区
  unauth / denied / busy   分别返回 401 / 403 / 429
  其他            401
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


class _State:
    def __init__(self):
        self.requests: list[dict] = []
        self.woken: set[str] = set()
        self.lock = threading.Lock()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # 不打印访问日志
        pass

    def _record(self, method, body=None):
        with self.server.state.lock:
            self.server.state.requests.append({
                "method": method,
                "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "cookies": self._cookies(),
                "body": body,
            })

    def _cookies(self) -> dict:
        out = {}
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, sep, value = part.strip().partition("=")
            if sep:
                out[name.strip()] = value
        return out

    def _send(self, status, payload=None, cookies=()):
        data = b"" if payload is None else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for c in cookies:
            self.send_header("Set-Cookie", c)
        self.end_headers()
        if data:
            self.wfile.write(data)

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        raw = self.rfile.read(n) if n else b""
        try:
            return json.loads(raw or b"{}")
        except ValueError:
            return {}

    def do_GET(self):
        path = urlsplit(self.path).path
        self._record("GET")
        if path == "/api/session":
            return self._session()
        self._send(404, {"error": "not found"})

    def do_POST(self):
        path = urlsplit(self.path).path
        body = self._body()
        self._record("POST", body)
        if path == "/api/hatch/vm/wake":
            with self.server.state.lock:
                self.server.state.woken.add(str(body.get("vm_id")))
            return self._send(200, {"ok": True})
        if path == "/api/hatch/token":
            return self._send(200, {"token": f"tok-{body.get('vmName', '')}", "notary_token": "notary-from-token"})
        if path == "/api/hatch/noise-notary-token":
            return self._send(200, {"notaryToken": "  notary-from-notary  "})
        self._send(404, {"error": "not found"})

    def _session(self):
        sess = self._cookies().get("hatch_sess", "")
        query = parse_qs(urlsplit(self.path).query)
        future = time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(time.time() + 86400))
        rotation = (
            f"hatch_sess=good-rotated; Path=/; Expires={future}; HttpOnly",
            "hatch_vml=vml-1; Path=/; Max-Age=172800",
        )
        if sess == "unauth":
            return self._send(401, {"error": "unauthorized"})
        if sess == "denied":
            return self._send(403, {"error": "forbidden"})
        if sess == "busy":
            return self._send(429, {"error": "rate limited"})
        if sess == "pending":
            return self._send(200, {"status": "pending"}, ("hatch_sess=pending-rotated; Path=/",))
        if sess == "sleepy":
            with self.server.state.lock:
                running = "vm-sleepy" in self.server.state.woken
            return self._send(200, {
                "status": "assigned", "vm_id": "vm-sleepy",
                "vm_state": "RUNNING" if running else "SUSPENDED",
                "endpoint_url": "https://vm-sleepy.metaaivm.com/",
            })
        if sess in ("good", "good-rotated", "good-rotated-2"):
            return self._send(200, {
                "status": "assigned", "vm_id": "vm-1", "vm_state": "RUNNING",
                "endpoint_url": "https://vm-1.metaaivm.com/",
            }, rotation)
        self._send(401, {"error": "unauthorized"})


class FakeMuse:
    """在本机随机端口上运行的模拟 Muse。"""

    def __init__(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.daemon_threads = True
        self.state = _State()
        self.httpd.state = self.state
        self._thread = None

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def start(self):
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    def requests(self, method: str | None = None, path: str | None = None) -> list[dict]:
        with self.state.lock:
            rows = list(self.state.requests)
        return [r for r in rows
                if (method is None or r["method"] == method)
                and (path is None or urlsplit(r["path"]).path == path)]
