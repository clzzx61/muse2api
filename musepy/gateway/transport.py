"""加密连接的收发：把本项目的连接库包装成通道客户端需要的接口。

使用同一个会话发起页面请求和加密连接，浏览器指纹、Cookie、代理与账号注册时保持一致。
"""

from __future__ import annotations

import threading

from curl_cffi import CurlError, CurlWsFlag, WebSocketClosed, WebSocketTimeout

from . import upstream as U


class SocketClosed(Exception):
    """连接已关闭。"""


class SocketError(Exception):
    """连接出错。"""


class CurlSocket:
    """一条加密连接。收发方法可从不同线程调用；接收只能由一个线程调用。"""

    def __init__(self, session, url: str, *, open_timeout: float = U.SOCKET_OPEN_TIMEOUT_S,
                 max_message_size: int = 16 * 1024 * 1024):
        self.url = url
        self._lock = threading.Lock()
        self._ws = session.ws_connect(url, timeout=open_timeout, max_message_size=max_message_size)

    def send(self, data: bytes) -> None:
        with self._lock:
            self._ws.send(bytes(data), CurlWsFlag.BINARY)

    def recv(self, timeout: float) -> bytes | None:
        """返回一条完整消息；等待超时返回 None；连接关闭抛出 SocketClosed。"""
        try:
            data, flags = self._ws.recv(timeout=timeout)
        except WebSocketTimeout:
            return None
        except WebSocketClosed as exc:
            raise SocketClosed(str(exc)) from exc
        except (CurlError, OSError) as exc:      # 关闭连接时连接库可能抛出系统级的套接字错误
            raise SocketError(f"{type(exc).__name__}: {exc}"[:200]) from exc
        if flags & int(CurlWsFlag.CLOSE):
            raise SocketClosed("对端关闭了连接")
        return bytes(data)

    def close(self) -> None:
        try:
            self._ws.close()
        except Exception:
            pass


class FetchResult:
    """一次页面请求的结果。status 为 0 表示请求没能发出或没有收到应答。"""

    __slots__ = ("status", "data")

    def __init__(self, status: int, data: dict):
        self.status = status
        self.data = data

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300


class CurlEnv:
    """通道客户端运行所需的两项能力：发页面请求、开加密连接。"""

    def __init__(self, session, base: str = U.SITE, *, fetch_timeout: float = 15.0,
                 open_timeout: float = U.SOCKET_OPEN_TIMEOUT_S):
        self.session = session
        self.base = base.rstrip("/")
        self.fetch_timeout = fetch_timeout
        self.open_timeout = open_timeout

    def fetch(self, method: str, path: str, headers: dict | None = None, body: str | None = None) -> FetchResult:
        url = path if path.startswith(("http://", "https://")) else self.base + path
        try:
            resp = self.session.request(method.upper(), url, headers=headers, data=body,
                                        timeout=self.fetch_timeout)
        except Exception:
            return FetchResult(0, {})
        data: dict = {}
        if resp.status_code < 500:
            try:
                parsed = resp.json()
            except Exception:
                parsed = None
            if isinstance(parsed, dict):
                data = parsed
        return FetchResult(resp.status_code, data)

    def open_socket(self, url: str) -> CurlSocket:
        return CurlSocket(self.session, url, open_timeout=self.open_timeout)
