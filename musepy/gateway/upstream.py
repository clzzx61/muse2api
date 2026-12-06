"""Muse 上游的全部地址、路径、名称与参数。

Muse 变动接口时只改这个文件，其他模块一律从这里取值，不各自写死。
这些值来自 Muse4AI 的实现与其公开的观察记录，属于待真实账号验证的假设。
"""

from __future__ import annotations

import re

# ── 站点与接口 ──
SITE = "https://muse.ai"
SESSION_PATH = "/api/session"                 # 会话状态；响应会轮换下发 Cookie
VM_WAKE_PATH = "/api/hatch/vm/wake"           # 唤醒账号的云端工作区
TOKEN_PATH = "/api/hatch/token"               # 直连通道的连接令牌
NOTARY_PATH = "/api/hatch/noise-notary-token"  # 直连通道的附加令牌（可选）
GATEWAY_URL = "wss://hatch.metaaivm.com/v1/noise"  # 直连通道入口

# ── 客户端标识 ──
APP_ID = "hatch-web"
NODE_ID = "muse-jp-reg"
CHAT_CAPABILITIES = (
    "chat_cancel",
    "delta_stream",
    "custom_reactions",
    "custom_reactions_facebook_thumbs_up_v1",
)

# ── Cookie ──
SESSION_COOKIE = "hatch_sess"                 # 唯一的必需项：登录凭据
# 其余为可选，存在时一并带上
OPTIONAL_COOKIES = (
    "hatch_native_auth_device", "hatch_gw", "hatch_vml", "datr", "ig_did", "wd", "dpr",
)

# ── 会话字段（接口返回里同一个含义可能有两种写法，这里统一取名）──
def pick(info: dict, *names, default=None):
    """按顺序取第一个存在且非空的字段。"""
    for name in names:
        value = info.get(name)
        if value not in (None, ""):
            return value
    return default


VM_ENDPOINT_KEYS = ("endpoint_url", "endpointUrl")
VM_ID_KEYS = ("vm_id", "vmId")
VM_STATE_KEYS = ("vm_state", "vmState")

# ── 云端工作区 ──
VM_DISABLED = "DISABLED"
_RUNNING = re.compile(r"^(running|live|ready)$", re.I)
VM_WAKE_WAIT_S = 90      # 等待工作区启动的最长时间
VM_WAKE_RETRY_S = 10     # 每隔多久重发一次唤醒请求
VM_WAKE_POLL_S = 2       # 每隔多久查一次状态


def vm_running(state) -> bool:
    """工作区是否已在运行。响应里没有这个字段时按已运行处理。"""
    if not isinstance(state, str) or state == "":
        return True
    return bool(_RUNNING.match(state))


# ── 直连通道 ──
MAX_FRAME_PAYLOAD = 65489      # 单个传输帧承载的最大明文长度
EVENT_BUFFER_MAX = 20000       # 待读取事件的缓冲上限
JSON_TIMEOUT_S = 30.0          # 等一次 JSON 应答
CONNECT_TIMEOUT_S = 240.0      # 一次完整连接（含唤醒工作区）的最长时间
SOCKET_OPEN_TIMEOUT_S = 30.0   # 等加密连接建立
HANDSHAKE_TIMEOUT_S = 30.0     # 等握手应答
FILE_HEAD_TIMEOUT_S = 60.0     # 等下载响应头
FILE_PIECE_WAIT_S = 20.0       # 下载时等下一段数据
FILE_TOTAL_TIMEOUT_S = 300.0   # 单个文件下载总时长
UPLOAD_CHUNK_BYTES = 512 * 1024
INLINE_DOC_MAX_BYTES = 2 * 1024 * 1024
UPLOAD_DIR = "workspace/user/files/"
HISTORY_LIMIT = 200
SESSION_LIST_LIMIT = 50
EVENT_LINE_MAX = 8 * 1024 * 1024
MAX_CHUNKS = 100000

# ── 上游返回的失败信号 ──
# 直连通道把 Muse 的报错归为四类风控信号，调用方据此决定账号状态，不做自动重试。
SIGNAL_ANOMALY = "anomaly"          # 判定异常行为
SIGNAL_CHECKPOINT = "checkpoint"    # 要求额外验证
SIGNAL_LOGIN = "needs_login"        # 要求重新登录
SIGNAL_QUOTA = "quota"              # 额度用尽
