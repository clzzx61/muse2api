"""Muse 直连通道：不依赖浏览器，直接与 Muse 的后端通信。

模块划分：
  upstream.py  所有 Muse 相关常量（Muse 变动时只改这里）
  proto.py     精简的数据编解码
  noise.py     加密握手
  transport.py 加密连接的收发
  client.py    连接、发送、接收、下载、上传
  events.py    事件与应答的解析
"""
