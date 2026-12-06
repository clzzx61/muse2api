"""阶段 2 离线测试：数据编解码、加密握手、通道客户端与本机模拟网关的端到端流程。

只连接本机的模拟服务（tests/fake_muse.py、tests/fake_gateway.py），不访问任何真实站点。
运行：python tests/test_gateway.py
"""

from __future__ import annotations

import queue
import threading
import time

import helpers
from fake_gateway import FakeGateway
from fake_muse import FakeMuse

CASES = []


def case(fn):
    CASES.append(fn)
    return fn


def _client(gw, muse, sess="good", **kw):
    """用账号 good 的会话，对着本机模拟站点和模拟网关建一个通道客户端。"""
    from museapi.session import open_account_session
    from musepy.gateway.client import GatewayClient
    from musepy.gateway.transport import CurlEnv

    session = open_account_session({"cookies": {"hatch_sess": sess}}, base=muse.base)
    env = CurlEnv(session, base=muse.base, open_timeout=5.0)
    client = GatewayClient(env, gateway_url=gw.url, sleep=lambda s: None, **kw)
    client._session = session
    return client


# ════════════════════════ 编解码与握手 ════════════════════════


@case
def proto_roundtrip_and_errors():
    from musepy.gateway import proto

    msg = (proto.field_varint(1, 7) + proto.field_string(2, "日本語テキスト")
           + proto.field_bytes(3, b"\x00\xff\x10") + proto.field_varint(4, 2 ** 62)
           + proto.field_varint(5, 300) + proto.field_varint(1, 9))
    f = proto.decode_fields(msg)
    assert proto.num(f, 1) == 7 and f[1] == [7, 9]
    assert proto.get_str(f, 2) == "日本語テキスト" and proto.get_bytes(f, 3) == b"\x00\xff\x10"
    assert proto.num(f, 4) == 2 ** 62 and proto.num(f, 5) == 300
    assert proto.varint(0) == b"\x00" and proto.varint(127) == b"\x7f" and proto.varint(128) == b"\x80\x01"
    for bad in (b"\x08", b"\x12\x05ab", b"\x0f"):
        try:
            proto.decode_fields(bad)
        except proto.ProtoError:
            pass
        else:
            raise AssertionError(f"应当报格式错误: {bad!r}")
    fixed = proto.field_bytes(9, b"") + b"\x0d" + b"\x01\x02\x03\x04" + b"\x11" + b"\x01" * 8
    g = proto.decode_fields(fixed)
    assert proto.num(g, 9, 5) == 5 and len(g[1][0]) == 4 and len(g[2][0]) == 8   # 4 字节与 8 字节定长


@case
def noise_handshake_both_sides_and_tamper_detection():
    from cryptography.exceptions import InvalidTag
    from musepy.gateway import noise, proto

    to_responder, to_initiator = queue.Queue(), queue.Queue()

    def exchange(m1):
        to_responder.put(m1)
        return to_initiator.get(timeout=5)

    def deliver(m3):
        to_responder.put(m3)

    result = {}

    def run_initiator():
        result["tx"] = noise.initiator_handshake(exchange, deliver, proto.field_bytes(1, b"i" * 32))

    t = threading.Thread(target=run_initiator)
    t.start()
    m1 = to_responder.get(timeout=5)
    assert len(m1) == 66, len(m1)                      # 临时公钥 32 字节 + 负载字段头 2 字节 + 负载 32 字节
    first = iter([m1])

    def responder_receive():
        try:
            return next(first)
        except StopIteration:
            return to_responder.get(timeout=5)         # 第三条消息

    tx_r, payload1 = noise.responder_handshake(responder_receive, to_initiator.put, b"")
    t.join(timeout=5)
    tx_i = result["tx"]

    # 两个方向的加解密互通，计数器随次数递增
    a = tx_i.send.encrypt(b"", b"hello")
    assert tx_r.recv.decrypt(b"", a) == b"hello" and tx_r.recv.n == 1
    b = tx_r.send.encrypt(b"", b"world")
    assert tx_i.recv.decrypt(b"", b) == b"world"
    c = tx_i.send.encrypt(b"", b"again")
    assert tx_i.send.n == 2 and tx_r.recv.decrypt(b"", c) == b"again"

    # 密文被改动一个字节就必须失败
    try:
        tx_r.recv.decrypt(b"", a[:-1] + bytes([a[-1] ^ 1]))
    except InvalidTag:
        pass
    else:
        raise AssertionError("被改动的密文不应当解密成功")


@case
def handshake_reports_a_server_challenge():
    from musepy.gateway import noise, proto

    to_responder, to_initiator = queue.Queue(), queue.Queue()

    def run():
        try:
            noise.initiator_handshake(lambda m1: (to_responder.put(m1), to_initiator.get(timeout=5))[1],
                                      to_responder.put, proto.field_bytes(1, b"x" * 32))
        except noise.HandshakeError as err:
            to_responder.put(err)

    threading.Thread(target=run, daemon=True).start()
    m1 = to_responder.get(timeout=5)                  # 第一条消息
    challenge = proto.field_varint(1, 1) + proto.field_varint(2, 2) + proto.field_bytes(3, b"k" * 32)
    first = iter([m1])

    def receive():
        try:
            return next(first)
        except StopIteration:
            item = to_responder.get(timeout=5)
            if not isinstance(item, bytes):
                to_responder.put(item)                # 发起端已中止：把结果放回，供下面检查
                raise ConnectionError("发起端已中止握手")
            return item

    try:
        noise.responder_handshake(receive, to_initiator.put, challenge)
    except ConnectionError:
        pass
    err = to_responder.get(timeout=5)
    assert isinstance(err, noise.HandshakeError) and err.step == "challenge", err


# ════════════════════════ 信号识别 ════════════════════════


@case
def signal_classification():
    from musepy.gateway import signals as S
    from musepy.gateway import upstream as U

    assert S.classify_signal(403, None, "We’ve noticed unusual activity on your account") == U.SIGNAL_ANOMALY
    assert S.classify_signal(200, "checkpoint", None) == U.SIGNAL_CHECKPOINT
    assert S.classify_signal(429, None, None) == U.SIGNAL_QUOTA
    assert S.classify_signal(403, None, None) == U.SIGNAL_LOGIN
    assert S.classify_signal(200, None, "Please log in again to continue") == U.SIGNAL_LOGIN
    assert S.classify_signal(502, None, "bad gateway") is None
    assert S.is_direct("DIRECT") and S.is_direct("PROXY 1.2.3.4:8; ") and not S.is_direct("PROXY 127.0.0.1:7890")


# ════════════════════════ 端到端：模拟站点 + 模拟网关 ════════════════════════


@case
def end_to_end_chat_history_files_and_upload():
    from musepy.gateway import events as E

    with FakeMuse() as muse, FakeGateway() as gw:
        client = _client(gw, muse)
        try:
            info = client.connect()
            assert info == {"vm_state": "RUNNING", "woke": False}, info
            assert client.is_open() and client.state()["open"]

            # 连接顺序与参数
            posts = [(r["path"], r["body"]) for r in muse.requests("POST")]
            assert ("/api/hatch/token", {"vmAddress": "https://vm-1.metaaivm.com/", "vmName": "vm-1"}) in posts, posts
            assert [p for p, _ in posts if p == "/api/hatch/noise-notary-token"]
            assert [p for p, _ in posts if p == "/api/hatch/vm/wake"] == []      # 已运行，不唤醒
            q = gw.queries[0]
            assert q["vm_id"] == "vm-1" and q["auth_token"] == "tok-vm-1", q
            assert q["notary_token"] == "notary-from-notary" and q["app_id"] == "hatch-web" and q["request_id"]

            # 发送一轮对话并确认
            sid = "11111111-2222-3333-4444-555555555555"
            stream = client.send_chat(sid, [{"type": "text", "text": "a cat on a sofa"}])
            st = client.wait(stream, 10, True)
            assert st is not None and st.done and st.status == 200, (
                None if st is None else (st.status, st.done, st.reset, st.last))
            ack = E.normalise_ack(st.last)
            assert ack["ok"] is True and ack["session_id"] == sid and ack["is_thread"] is True, ack
            client.forget(stream)
            sent = [r for r in gw.requests if r["path"] == "/chat/stream"][0]
            assert sent["method"] == "POST" and sent["headers"].get("x-app-id") == "hatch-web"
            assert '"a cat on a sofa"' in sent["body"].decode("utf-8")

            # 订阅后能收到事件，并解析出文件
            sub = client.subscribe(sid)
            cursor = 0
            kinds = []
            files = []
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and "done" not in kinds:
                evs, cursor, _ = client.drain(cursor)
                for ev in evs:
                    n = E.normalise_event(ev["rec"], ev["at"])
                    kinds.append(n["kind"])
                    files += n.get("files") or []
                client.trim(cursor)
                time.sleep(0.05)
            assert {"user", "status", "files", "done"} <= set(kinds), kinds
            assert files and files[0]["path"] == "/workspace/user/media_library/image/out.png", files
            assert files[0]["mime"] == "image/png" and files[0]["byte_len"] > 0

            # 历史与会话列表
            status, data, reset = client.history(sid)
            assert status == 200, (status, reset)
            hist = E.normalise_history(data)
            assert hist["user_msgs"] == 2 and hist["turns"][-1]["user"]["text"] == "a cat on a sofa", hist
            assert hist["turns"][-1]["assistant"]["text"] == "hi there" and hist["unknown_shape"] is False, hist
            assert E.turn_looks_done(hist["turns"][-1])
            status, data, reset = client.sessions(5)
            assert status == 200 and E.normalise_session_list(data)[0]["id"] == "s-1"

            # 下载：应答头与正文分段到达
            got = client.fetch_file(files[0]["path"], timeout_s=10)
            assert got["status"] == 200 and got["content_type"] == "image/png", got
            assert got["data"] == gw.files["workspace/user/media_library/image/out.png"]
            missing = client.fetch_file("/workspace/nope.png", timeout_s=10)
            assert missing["status"] == 404

            # 上传：分两段以上写入、核对大小、改名，临时文件被清理
            payload = bytes(range(256)) * 3000                     # 768000 字节，超过单段上限
            path = client.upload_file(payload, "季度 报告.v1.pdf")
            assert path.startswith("workspace/user/files/") and ".." not in path
            leaf = path.rsplit("/", 1)[-1]
            assert leaf.isascii() and all(c.isalnum() or c in "._-" for c in leaf), leaf
            assert leaf.endswith(".pdf") and gw.uploaded.get(path) == payload
            assert not [p for p in gw.uploaded if ".upload-" in p], list(gw.uploaded)
            ops = [r["path"] for r in gw.requests
                   if r["path"].startswith("/fs/") and not r["path"].startswith("/fs/raw/")]
            assert ops[0] == "/fs/write" and "/fs/stat" in ops and ops[-1] == "/fs/rename", ops
            assert client.fs("delete", {"path": "/etc/passwd"})["error"] == "refused"

            # 只读自检
            assert client.probe()["ok"] is True
        finally:
            client.close()
            client._session.close()
        assert not client.is_open()


@case
def connect_wakes_a_sleeping_workspace():
    with FakeMuse() as muse, FakeGateway() as gw:
        client = _client(gw, muse, sess="sleepy")
        try:
            info = client.connect()
            assert info == {"vm_state": "RUNNING", "woke": True}, info
            wakes = muse.requests("POST", "/api/hatch/vm/wake")
            assert len(wakes) == 1 and wakes[0]["body"] == {"vm_id": "vm-sleepy", "retry_count": 0}, wakes
            assert gw.queries[0]["vm_id"] == "vm-sleepy"
        finally:
            client.close()
            client._session.close()


@case
def connect_failures_are_reported_by_step():
    from musepy.gateway.client import GatewayError

    with FakeMuse() as muse, FakeGateway() as gw:
        for sess, step, status in (("unauth", "session", 401), ("pending", "session", 200), ("nope", "session", 401)):
            client = _client(gw, muse, sess=sess)
            try:
                client.connect()
            except GatewayError as err:
                assert (err.step, err.status, err.reason) == (step, status, "connect_failed"), (sess, err.step, err.status)
            else:
                raise AssertionError(f"{sess} 不应当连接成功")
            finally:
                client.close()
                client._session.close()
        assert gw.queries == []                          # 没有走到建立连接那一步

    # 模拟网关在握手时要求额外验证
    with FakeMuse() as muse, FakeGateway(challenge=True) as gw:
        client = _client(gw, muse)
        try:
            client.connect()
        except GatewayError as err:
            assert err.step == "challenge", err.step
        else:
            raise AssertionError("要求额外验证时不应当连接成功")
        finally:
            client.close()
            client._session.close()
        assert not client.is_open()


@case
def refused_send_and_server_disconnect_are_surfaced():
    from musepy.gateway import events as E, signals as S
    from musepy.gateway import upstream as U

    with FakeMuse() as muse:
        gw = FakeGateway().start()
        client = _client(gw, muse)
        try:
            client.connect()
            # 429：额度用尽
            stream = client.send_chat("s-refuse", [{"type": "text", "text": "please REFUSE this"}])
            st = client.wait(stream, 10, True)
            ack = E.normalise_ack(st.last)
            assert st.status == 429 and ack["ok"] is False and ack["error"]["code"] == "rate_limited", (st.status, ack)
            assert S.classify_signal(st.status, ack["error"]["code"], ack["error"]["message"]) == U.SIGNAL_QUOTA

            # 服务端断开：未完成的数据流被标记为中断
            sub = client.subscribe("s-1")
            assert client.wait(sub, 1, True).done is False
            gw.stop()
            st = client.wait(sub, 10, True)
            assert st.done and st.reset and st.reset["reason"] == "stream closed", st.reset
            assert not client.is_open() and client.closed
        finally:
            client.close()
            client._session.close()
            gw.stop()


@case
def stream_cannot_be_used_after_close():
    from musepy.gateway.client import GatewayError

    with FakeMuse() as muse, FakeGateway() as gw:
        client = _client(gw, muse)
        client.connect()
        client.close()
        try:
            client.request("GET", "/api/session/list?limit=1")
        except GatewayError as err:
            assert err.reason == "stream_lost"
        else:
            raise AssertionError("连接关闭后不应当还能发送")


if __name__ == "__main__":
    raise SystemExit(1 if helpers.run_cases(CASES, "Muse 直连通道") else 0)
