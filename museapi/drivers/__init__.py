"""对接层：把一次生成请求交给某个具体方式去完成。

目前有两种实现：
  gateway  直连 Muse 的加密通道（默认）
  mock     离线模拟，只用于测试与演示
"""

from .base import Attachment, Driver, TurnRequest, TurnResult

__all__ = ["Attachment", "Driver", "TurnRequest", "TurnResult"]
