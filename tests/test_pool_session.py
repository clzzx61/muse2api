"""阶段 1 离线测试：账号表增量字段、账号池调度、续期与唤醒、定时续期、密钥、任务、媒体。

只连接本机的模拟 Muse（tests/fake_muse.py），不访问任何真实站点。
运行：python tests/test_pool_session.py
"""

from __future__ import annotations

import time

import helpers
from fake_muse import FakeMuse

CASES = []


def case(fn):
    CASES.append(fn)
    return fn


def _add(db, email, sess="sess-1", proxy="", **extra):
    d = {"email": email, "session_token": sess, "proxy": proxy, "status": "redeemed",
         "impersonate": "chrome142", "cookies": {"hatch_sess": sess, "datr": "d1"}}
    d.update(extra)
    db.save_registered(d)
    return db.pool_account(email)


# ════════════════════════ 保存与字段 ════════════════════════


@case
def save_keeps_pool_fields_and_merges_cookies():
    with helpers.temp_db() as db:
        acc = _add(db, "a@x.com", proxy="127.0.0.1:7890")
        assert acc["proxy"] == "127.0.0.1:7890" and acc["impersonate"] == "chrome142"
        assert acc["cookies"] == {"hatch_sess": "sess-1", "datr": "d1"}

        leased = db.pool_lease(2)
        assert leased and leased["email"] == "a@x.com" and leased["in_flight"] == 0
        db.pool_set_state("a@x.com", "disabled", "manual")

        # 再次保存（例如补兑换结果）：池状态与并发必须保留，Cookie 按名称合并
        db.save_registered({"email": "a@x.com", "status": "redeemed", "own_code": "CODE-1",
                            "cookies": {"hatch_sess": "sess-2", "datr": ""}})
        row = db.pool_account("a@x.com")
        assert row["pool_state"] == "disabled", row
        assert row["in_flight"] == 1, row
        assert row["cookies"] == {"hatch_sess": "sess-2"}, row   # 空值表示服务端清除
        assert row["session_token"] == "sess-2" and row["cookie_header"] == "hatch_sess=sess-2", row
        assert db.get_registered("a@x.com")["own_code"] == "CODE-1"
        assert db.get_registered("a@x.com")["proxy"] == "127.0.0.1:7890"
        # 只带会话、没带 Cookie 的旧式保存也能补出 hatch_sess
        db.save_registered({"email": "b@x.com", "session_token": "only-sess"})
        assert db.pool_account("b@x.com")["cookies"] == {"hatch_sess": "only-sess"}


@case
def migration_adds_columns_to_old_database():
    """旧库（没有池字段）启动时应自动补齐字段与新表。"""
    import sqlite3
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        old = Path(tmp) / "old.db"
        con = sqlite3.connect(old)
        con.execute("CREATE TABLE registered (email TEXT PRIMARY KEY, password TEXT, account_id TEXT, "
                    "access_token TEXT, session_token TEXT, refresh_token TEXT, id_token TEXT, "
                    "device_id TEXT, csrf_token TEXT, cookie_header TEXT, totp_secret TEXT, "
                    "totp_factor_id TEXT, status TEXT, stage TEXT, own_code TEXT, used_invite_code TEXT, "
                    "ip TEXT, extra_json TEXT, created_at REAL)")
        con.execute("INSERT INTO registered(email, session_token, status, created_at) VALUES('old@x.com','os','redeemed',1)")
        con.commit()
        con.close()

        from webui import db
        orig = db.DB_PATH
        db.close_connections()
        db.DB_PATH = old
        try:
            db.init_db()
            names = {r[1] for r in db._conn().execute("PRAGMA table_info(registered)")}
            for col, _ in db._POOL_REG_COLUMNS:
                assert col in names, col
            tables = {r[0] for r in db._conn().execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert {"api_keys", "api_jobs", "media_assets"} <= tables, tables
            db.init_db()  # 重复执行不应报错
            acc = db.pool_account("old@x.com")
            assert acc["cookies"] == {"hatch_sess": "os"} and acc["in_flight"] == 0
        finally:
            db.close_connections()
            db.DB_PATH = orig


# ════════════════════════ 账号池调度 ════════════════════════


@case
def lease_respects_cap_order_and_states():
    with helpers.temp_db() as db:
        _add(db, "a@x.com", "sa")
        _add(db, "b@x.com", "sb")
        _add(db, "c@x.com", "sc")
        first = db.pool_lease(1)
        second = db.pool_lease(1)
        third = db.pool_lease(1)
        assert {first["email"], second["email"], third["email"]} == {"a@x.com", "b@x.com", "c@x.com"}
        assert db.pool_lease(1) is None                 # 三个账号各占一个名额，没有多余名额
        extra = db.pool_lease(2)                        # 放宽到每个账号两个名额后可以再租
        assert extra and extra["email"] in {"a@x.com", "b@x.com", "c@x.com"}
        db.pool_release(extra["email"], "keep")
        for e in ("a@x.com", "b@x.com", "c@x.com"):
            db.pool_release(e, "ok")

        again = db.pool_lease(1)
        assert again and again["email"] != extra["email"]   # 最久未使用的先被选中
        db.pool_release("a@x.com", "keep")

        db.pool_release("b@x.com", "cooldown", cooldown_s=60, note="busy", error_class="quota")
        row = db.pool_account("b@x.com")
        assert row["pool_state"] == "cooldown" and row["cooldown_until"] > time.time() and row["fail_count"] == 1
        db.pool_release("b@x.com", "ok")             # 归还后仍在冷却，不能被 ok 覆盖成可用
        assert db.pool_account("b@x.com")["pool_state"] == "cooldown"
        got_any = db.pool_lease(1, "b@x.com")      # 冷却期内即使指定它，也只会租到别的账号
        assert got_any is None or got_any["email"] != "b@x.com"
        if got_any:
            db.pool_release(got_any["email"], "keep")

        # 冷却时间过去后可以再次租用，并恢复为可用
        with db._lock:
            db._conn().execute("UPDATE registered SET cooldown_until=? WHERE email='b@x.com'", (time.time() - 1,))
            db._conn().commit()
        got = db.pool_lease(1, "b@x.com")
        assert got and got["email"] == "b@x.com"
        assert db.pool_account("b@x.com")["pool_state"] == "idle"
        db.pool_release("b@x.com", "keep")
        assert {r["email"]: r["pool_state"] for r in db.pool_list()}["b@x.com"] == "idle"

        db.pool_set_state("c@x.com", "disabled")
        db.pool_set_state("a@x.com", "idle")
        db.pool_release("c@x.com", "ok")
        assert db.pool_account("c@x.com")["pool_state"] == "disabled"   # 停用的账号不会被自动恢复

        db.pool_release("a@x.com", "invalid", error_class="needs_login")
        assert db.pool_account("a@x.com")["pool_state"] == "invalid"
        db.pool_release("b@x.com", "cooldown", cooldown_s=60, error_class="technical")
        assert db.pool_lease(5) is None             # 冷却、停用、失效的都不可租用

        stats = db.pool_stats()
        assert stats["total"] == 3 and stats["cooldown"] == 1 and stats["disabled"] == 1 and stats["invalid"] == 1, stats


@case
def leased_account_applies_signal_outcomes():
    from museapi import errors, pool

    with helpers.temp_db() as db:
        db.set_setting("pool_account_concurrency", "1")   # 每个账号同时只跑一个任务
        _add(db, "a@x.com", "sa")
        _add(db, "b@x.com", "sb")
        _add(db, "c@x.com", "sc")
        _add(db, "d@x.com", "sd")
        _add(db, "e@x.com", "se")

        with pool.leased_account():
            pass
        assert db.pool_account("a@x.com")["pool_state"] == "idle"
        assert db.pool_account("a@x.com")["in_flight"] == 0
        assert db.pool_settings()["account_concurrency"] == 1

        try:
            with pool.leased_account("b@x.com"):
                raise errors.MuseSignalError("needs_login", "expired", 401)
        except errors.MuseSignalError:
            pass
        assert db.pool_account("b@x.com")["pool_state"] == "invalid"

        try:
            with pool.leased_account("c@x.com"):
                raise errors.MuseSignalError("quota", "limit", 429)
        except errors.MuseSignalError:
            pass
        row = db.pool_account("c@x.com")
        assert row["pool_state"] == "cooldown" and row["cooldown_until"] >= time.time() + 3500

        try:
            with pool.leased_account("d@x.com"):
                raise errors.JobCancelled()
        except errors.JobCancelled:
            pass
        assert db.pool_account("d@x.com")["pool_state"] == "idle"

        # 可用的账号全部占用后，没有账号可租
        held = [db.pool_lease(1, e) for e in ("a@x.com", "d@x.com", "e@x.com")]
        assert all(held) and db.pool_lease(1) is None
        try:
            with pool.leased_account():
                raise AssertionError("不应走到这里")
        except errors.NoAccountAvailable:
            pass


# ════════════════════════ 续期与唤醒（本机模拟 Muse）════════════════════════


@case
def renew_assigned_rotates_cookies_and_sends_right_headers():
    from museapi import session

    with FakeMuse() as muse, helpers.temp_db() as db:
        _add(db, "a@x.com", "good")
        res = session.renew_email("a@x.com", base=muse.base)
        assert res["ok"] and res["wake_ok"] and res["vm_id"] == "vm-1" and res["vm_state"] == "RUNNING", res
        assert res["cookies"]["hatch_sess"] == "good-rotated" and res["cookies"]["hatch_vml"] == "vml-1", res
        assert res["cookie_expires"]["hatch_sess"] > time.time() + 80000
        assert res["cookie_expires"]["hatch_vml"] > time.time() + 170000

        row = db.pool_account("a@x.com")
        assert row["session_token"] == "good-rotated" and row["cookies"]["hatch_vml"] == "vml-1"
        assert row["pool_state"] == "idle" and row["last_renewed_at"] and row["vm_state"] == "RUNNING"
        assert row["cookie_expires"]["hatch_sess"] > time.time() + 80000

        req = muse.requests("GET", "/api/session")[0]
        assert req["headers"].get("x-app-id") == "hatch-web"
        assert "hatch_sess=good" in req["headers"].get("cookie", "") and "datr=d1" in req["headers"].get("cookie", "")
        assert "Chrome/142" in req["headers"].get("user-agent", "")
        assert "vm_state=live" in req["path"]
        assert muse.requests("POST", "/api/hatch/vm/wake") == []   # 已运行的工作区不去唤醒


@case
def renew_handles_each_upstream_answer():
    from museapi import session

    with FakeMuse() as muse, helpers.temp_db() as db:
        _add(db, "p@x.com", "pending")
        res = session.renew_email("p@x.com", base=muse.base)
        assert not res["ok"] and res["error_class"] == "session_unassigned", res
        assert res["cookies"].get("hatch_sess") == "pending-rotated", res   # 未分配也保留新 Cookie
        row = db.pool_account("p@x.com")
        assert row["session_token"] == "pending-rotated" and row["pool_state"] == "cooldown", row

        _add(db, "u@x.com", "unauth")
        res = session.renew_email("u@x.com", base=muse.base)
        assert res["error_class"] == "invalid" and db.pool_account("u@x.com")["pool_state"] == "invalid", res

        _add(db, "d@x.com", "denied")
        res = session.renew_email("d@x.com", base=muse.base)
        # 访问被拒不能判定会话失效：进入冷却，而不是标记失效
        assert res["error_class"] == "forbidden" and db.pool_account("d@x.com")["pool_state"] == "cooldown", res

        _add(db, "b@x.com", "busy")
        res = session.renew_email("b@x.com", base=muse.base)
        assert res["error_class"] == "quota", res

        # 网络错误：地址连不上
        _add(db, "n@x.com", "good")
        res = session.renew_email("n@x.com", base="http://127.0.0.1:9")
        assert res["error_class"] == "network" and not res["ok"], res

        # 失效的账号续期成功后恢复可用；停用的账号保持停用
        db.pool_set_state("u@x.com", "idle")
        _add(db, "u@x.com", "good")
        res = session.renew_email("u@x.com", base=muse.base)
        assert res["ok"] and db.pool_account("u@x.com")["pool_state"] == "idle", res
        db.pool_set_state("d@x.com", "disabled")
        _add(db, "d@x.com", "good")
        session.renew_email("d@x.com", base=muse.base)
        assert db.pool_account("d@x.com")["pool_state"] == "disabled"


@case
def renew_wakes_a_suspended_workspace():
    from museapi import session

    with FakeMuse() as muse, helpers.temp_db() as db:
        _add(db, "s@x.com", "sleepy")
        res = session.renew_email("s@x.com", base=muse.base)
        assert res["ok"] and res["wake_ok"] and res["vm_state"] == "RUNNING", res
        wakes = muse.requests("POST", "/api/hatch/vm/wake")
        assert len(wakes) == 1 and wakes[0]["body"]["vm_id"] == "vm-sleepy", wakes

        # 关闭唤醒时只读取状态，不发唤醒请求（先清掉上一步的唤醒记录）
        muse.state.woken.clear()
        _add(db, "s2@x.com", "sleepy")
        res = session.renew_account(db.pool_account("s2@x.com"), base=muse.base, wake=False)
        assert res["ok"] and not res["wake_ok"] and res["vm_state"] == "SUSPENDED", res
        assert len(muse.requests("POST", "/api/hatch/vm/wake")) == 1


@case
def keepalive_renews_only_due_accounts():
    from museapi import session
    from museapi.keepalive import KeepaliveWorker

    with FakeMuse() as muse, helpers.temp_db() as db:
        _add(db, "a@x.com", "good")
        _add(db, "b@x.com", "good")
        _add(db, "off@x.com", "good")
        _add(db, "none@x.com", "")            # 没有会话的账号不处理
        db.pool_set_state("off@x.com", "disabled")
        worker = KeepaliveWorker(renew_fn=lambda acc: session.renew_and_store(acc, base=muse.base))
        summary = worker.run_due()
        assert summary["total"] == 2 and summary["ok"] == 2, summary
        assert {r["email"] for r in summary["results"]} == {"a@x.com", "b@x.com"}
        assert db.pool_account("a@x.com")["last_renewed_at"]
        assert db.pool_account("off@x.com")["pool_state"] == "disabled"
        assert len(muse.requests("GET", "/api/session")) == 2

        again = worker.run_due()               # 刚续过，不到间隔不再请求
        assert again["total"] == 0 and len(muse.requests("GET", "/api/session")) == 2
        assert worker.status()["last_summary"]["total"] == 0

        worker.start()
        assert worker.running
        worker.stop()
        assert not worker.running


# ════════════════════════ 密钥、任务、媒体 ════════════════════════


@case
def api_keys_create_check_revoke():
    with helpers.temp_db() as db:
        kid, key = db.create_api_key("测试")
        assert key.startswith("msk_") and len(key) > 30
        found = db.check_api_key(key)
        assert found and found["id"] == kid and found["name"] == "测试"
        assert db.check_api_key("msk_wrong") is None and db.check_api_key("") is None
        rows = db.list_api_keys()
        assert len(rows) == 1 and rows[0]["prefix"] == key[:11] and "key_sha256" not in rows[0]
        assert db.revoke_api_key(kid) and db.revoke_api_key(kid) is False
        assert db.check_api_key(key) is None
        assert db.get_setting("pool_account_concurrency", "2") == "2"


@case
def jobs_are_idempotent_per_key_and_track_files():
    with helpers.temp_db() as db:
        a = db.create_job("j1", "chat", prompt="hi", request_id="r1", api_key_id="k1")
        b = db.create_job("j2", "chat", prompt="hi again", request_id="r1", api_key_id="k1")
        assert a["id"] == "j1" and not a["reused"] and b["id"] == "j1" and b["reused"], (a, b)
        c = db.create_job("j3", "chat", prompt="other key", request_id="r1", api_key_id="k2")
        assert c["id"] == "j3" and not c["reused"]      # 不同密钥的同一请求编号互不影响
        assert db.create_job("j4", "image", prompt="x")["state"] == "queued"

        db.update_job("j1", state="running", account_email="a@x.com", started_at=1.5)
        job = db.get_job("j1")
        assert job["state"] == "running" and job["account_email"] == "a@x.com" and job["started_at"] == 1.5
        db.update_job("j1", state="failed", error="E" * 900)
        assert len(db.get_job("j1")["error"]) == 500
        db.update_job("j1", no_such_field="ignored")

        db.insert_media("m1", "j1", "a.webp", "/tmp/a.webp", "image/webp", "image", 123, "cat")
        db.insert_media("m2", "j0", "b.mp4", "/tmp/b.mp4", "video/mp4", "video", 456)
        assert [f["filename"] for f in db.job_files("j1")] == ["a.webp"]
        assert db.get_media("a.webp")["bytes"] == 123 and db.get_media("zz") is None
        assert [m["filename"] for m in db.list_media(kind="video")] == ["b.mp4"]
        assert sorted(j["id"] for j in db.list_jobs()) == ["j1", "j3", "j4"]
        removed = db.delete_media("b.mp4")
        assert removed["path"] == "/tmp/b.mp4" and db.delete_media("b.mp4") is None


if __name__ == "__main__":
    raise SystemExit(1 if helpers.run_cases(CASES, "账号池与续期") else 0)
