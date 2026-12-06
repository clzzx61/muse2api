"""离线测试的公共辅助：临时数据库、用例登记、禁止访问本机以外地址。

所有测试只连接本机模拟服务。运行测试时会给 Python 的网络连接加一道拦截：
凡是连向本机以外的地址一律报错，避免测试代码因失误连到真实站点。
"""

from __future__ import annotations

import contextlib
import ipaddress
import socket
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@contextlib.contextmanager
def temp_db():
    """把数据库切到临时文件，测试结束后关闭连接并还原，不触碰真实的 webui.db。"""
    from webui import db

    orig = db.DB_PATH
    db.close_connections()
    db.DB_PATH = Path(tempfile.mkdtemp(prefix="muse-test-")) / "test.db"
    db._invite_inflight.clear()
    db.init_db()
    try:
        yield db
    finally:
        db.close_connections()
        db.DB_PATH = orig
        db._invite_inflight.clear()


@contextlib.contextmanager
def loopback_only():
    """拦截 Python 套接字：只允许连接本机回环地址。"""
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def _check(address):
        try:
            host = address[0]
            ip = ipaddress.ip_address(host)
        except (ValueError, IndexError, TypeError):
            return  # 域名或非标准地址：不做判断
        if not ip.is_loopback:
            raise OSError(f"测试禁止连接本机以外的地址: {host}")

    def connect(self, address):
        _check(address)
        return real_connect(self, address)

    def connect_ex(self, address):
        _check(address)
        return real_connect_ex(self, address)

    socket.socket.connect = connect
    socket.socket.connect_ex = connect_ex
    try:
        yield
    finally:
        socket.socket.connect = real_connect
        socket.socket.connect_ex = real_connect_ex


def run_cases(cases: list, title: str) -> int:
    """依次执行用例，打印通过或失败，返回失败数量。"""
    print(f"===== {title} =====")
    failed = 0
    with loopback_only():
        for fn in cases:
            try:
                fn()
                print(f"[PASS] {fn.__name__}")
            except Exception as exc:
                failed += 1
                print(f"[FAIL] {fn.__name__}: {type(exc).__name__}: {exc}")
                traceback.print_exc()
    print(f"{title}：通过 {len(cases) - failed}/{len(cases)}")
    return failed
