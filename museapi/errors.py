"""账号池与对外接口使用的异常。"""

from __future__ import annotations


class UpstreamError(Exception):
    """对接 Muse 时的技术性失败（连接、协议、下载等）。"""

    def __init__(self, message: str, cls: str = "UPSTREAM_ERROR"):
        super().__init__(message)
        self.cls = cls


class RequestError(ValueError):
    """调用方提交的请求内容不合法。"""


class MuseSignalError(UpstreamError):
    """Muse 明确返回的风控或状态信号。调用方据此调整账号状态，不做自动重试。

    signal 取值见 musepy.gateway.upstream：
      needs_login  要求重新登录       -> 会话失效
      quota        额度用尽           -> 冷却
      anomaly      判定异常行为       -> 长时间冷却
      checkpoint   要求额外验证       -> 冷却
    """

    def __init__(self, signal: str, message: str = "", status: int | None = None):
        super().__init__(message or signal, cls=f"SIGNAL_{signal.upper()}")
        self.signal = signal
        self.status = status


class NoAccountAvailable(Exception):
    """账号池里没有可租用的账号。"""


class JobCancelled(Exception):
    """任务已被取消。"""


class NotReady(Exception):
    """功能尚未具备条件（例如没有任何可用账号）。"""
