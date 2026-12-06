#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""真实账号探测工具（手动运行，平时不要执行）。

用途：拿到第一个真实账号后，逐项确认直连方式当前是否可用。
只有在你明确执行它的时候才会连接 Muse。

    python tools/probe_account.py 邮箱             前三步：会话有效、取到连接令牌、加密连接建立
    python tools/probe_account.py 邮箱 --send      再加第四步：发出一条消息并等待回复

每一步都会打印通过或失败，以及失败时停在哪一步。
"""

from __future__ import annotations

import argparse
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    ap = argparse.ArgumentParser(description="用真实账号逐项确认直连方式是否可用")
    ap.add_argument("email", help="账号池里的账号邮箱")
    ap.add_argument("--send", action="store_true", help="额外发送一条消息并等待回复（会消耗该账号的额度）")
    ap.add_argument("--prompt", default="Reply with exactly one word: pong", help="--send 时发送的内容")
    args = ap.parse_args()

    from webui import db
    from museapi import session
    from museapi.drivers.base import TurnRequest
    from museapi.drivers.gateway_driver import GatewayDriver
    from musepy.gateway import events as E
    from musepy.gateway.client import GatewayClient
    from musepy.gateway.transport import CurlEnv

    account = db.pool_account(args.email)
    if not account:
        print(f"[失败] 账号池里没有 {args.email}")
        return 2
    print(f"账号：{account['email']}　代理：{account.get('proxy') or '未记录'}　指纹：{account.get('impersonate') or 'chrome142'}")

    # 第一步：会话是否有效，并顺便续期、唤醒工作区
    res = session.renew_and_store(account)
    if not res["ok"]:
        print(f"[失败] 第一步 会话无效：{res['error_class']} {res['message']}")
        return 1
    print(f"[通过] 第一步 会话有效，工作区 {res['vm_id']} 状态 {res['vm_state']}")
    account = db.pool_account(args.email) or account       # 续期可能更新了 Cookie

    # 第二、三步：取连接令牌、建立加密连接，并读取一页会话列表
    sess = session.open_account_session(account, impersonate=account.get("impersonate") or "chrome142")
    client = GatewayClient(CurlEnv(sess), clock=time.monotonic)
    try:
        try:
            info = client.connect()
        except Exception as exc:
            print(f"[失败] 连接没有建立：{exc}")
            return 1
        print(f"[通过] 第二步 取到连接令牌")
        print(f"[通过] 第三步 加密连接已建立（工作区状态 {info.get('vm_state')}）")
        status, data, _reset = client.sessions(5)
        items = E.normalise_session_list(data) if status == 200 else None
        if status != 200 or items is None:
            print(f"[失败] 读取会话列表返回 HTTP {status}，数据格式{'不符' if status == 200 else '异常'}")
            return 1
        print(f"[通过] 读取到 {len(items)} 个会话")

        if not args.send:
            print("未发送消息。确认要测试对话时加 --send。")
            return 0
    finally:
        client.close()
        sess.close()

    # 第四步：发送一条消息并等待回复
    driver = GatewayDriver()
    result = driver.run_turn(account, TurnRequest(kind="chat", text=args.prompt), threading.Event())
    text = (result.text or "").strip()
    if not text:
        print("[失败] 第四步 没有收到回复文字")
        return 1
    print(f"[通过] 第四步 收到回复：{text[:200]}")
    print("四步全部通过，直连方式当前可用。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
