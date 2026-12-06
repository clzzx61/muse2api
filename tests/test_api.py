"""阶段 3 离线测试：消息转换、任务队列、对外接口与管理接口。

对话与生图通过本机模拟站点 + 模拟网关走直连实现；另用离线模拟实现覆盖不依赖账号的路径。
只连接本机模拟服务，不访问任何真实站点：测试期间续期的默认站点地址也被指向本机模拟服务。
运行：python tests/test_api.py
"""

from __future__ import annotations

import base64
import json
import time

import helpers
from fake_gateway import FakeGateway
from fake_muse import FakeMuse

CASES = []


def case(fn):
    CASES.append(fn)
    return fn


PNG = b"\x89PNG-fake-image-bytes" * 40
PNG_B64 = base64.b64encode(PNG).decode()
DATA_URL = "data:image/png;base64," + PNG_B64


def _add_account(db, email, sess="good"):
    db.save_registered({"email": email, "session_token": sess, "status": "redeemed",
                        "cookies": {"hatch_sess": sess}, "impersonate": "chrome142"})


class Env:
    """临时数据库 + 本机模拟站点与网关，并把全局任务执行器切到指向模拟服务的直连实现。"""

    def __enter__(self):
        self._db_cm = helpers.temp_db()
        self.db = self._db_cm.__enter__()
        self.muse = FakeMuse().__enter__()
        self.gw = FakeGateway(files={"workspace/user/media_library/image/out.png": PNG,
                                     "workspace/user/media_library/video/out.mp4": b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 96}).__enter__()
        from museapi import jobs, session
        self.jobs, self.session = jobs, session
        self._driver, self._root = jobs.JOBS.driver, jobs.JOBS.media.root
        self._base = session.DEFAULT_BASE
        session.DEFAULT_BASE = self.muse.base
        from museapi.drivers.gateway_driver import GatewayDriver
        short = {"chat": 20.0, "image": 20.0, "video": 20.0}      # 测试里不等真实时长
        jobs.JOBS.driver = GatewayDriver(base=self.muse.base, gateway_url=self.gw.url,
                                         sleep=lambda s: None, timeouts=short)
        jobs.JOBS.media.root = self.db.DB_PATH.parent / "media"
        jobs.JOBS.start()
        return self

    def __exit__(self, *exc):
        self.jobs.JOBS.stop()
        self.jobs.JOBS.driver, self.jobs.JOBS.media.root = self._driver, self._root
        self.session.DEFAULT_BASE = self._base
        self.gw.__exit__(*exc)
        self.muse.__exit__(*exc)
        self._db_cm.__exit__(*exc)

    def client(self):
        from fastapi.testclient import TestClient
        from webui.app import app
        return TestClient(app)

    def key(self, name="测试"):
        kid, key = self.db.create_api_key(name)
        return {"Authorization": f"Bearer {key}"}


def _sse_payloads(text: str) -> list:
    out = []
    for line in text.splitlines():
        if line.startswith("data: "):
            body = line[6:]
            if body != "[DONE]":
                out.append(json.loads(body))
    return out


# ════════════════════════ 消息转换 ════════════════════════


@case
def prompt_conversion():
    from museapi import errors, prompt as P

    assert P.resolve_model("gpt-4o") == ("muse-chat", "chat")
    assert P.resolve_model("dall-e-3") == ("muse-image", "image")
    assert P.resolve_model(None) == ("muse-chat", "chat")
    assert P.resolve_model("something-else")[0] == "muse-chat"

    fl = P.flatten_messages([
        {"role": "system", "content": "你是助手"},
        {"role": "user", "content": "第一问"},
        {"role": "assistant", "content": "第一答"},
        {"role": "user", "content": [{"type": "text", "text": "看图"},
                                     {"type": "image_url", "image_url": {"url": DATA_URL}}]},
    ])
    assert fl.prompt.startswith("你是助手") and "第一问" in fl.prompt and fl.prompt.rstrip().endswith("不要复述前面的内容。")
    assert len(fl.images) == 1 and fl.images[0].data == PNG and fl.images[0].filename.endswith(".png")
    single = P.flatten_messages([{"role": "user", "content": "只有一句"}])
    assert single.prompt == "只有一句"
    assert P.flatten_messages([], "直接给提示词").prompt == "直接给提示词"

    assert P.aspect_ratio("1792x1024") == "16:9" and P.aspect_ratio("1024x1792") == "9:16"
    assert P.aspect_ratio("1:1") == "1:1" and P.aspect_ratio("") == "" and P.aspect_ratio("big") == ""
    assert P.image_text("a cat", "1024x1024", False) == "Generate an image: a cat Aspect ratio 1:1."
    assert P.image_text("a cat", None, True) == "Edit the attached image: a cat"
    assert P.video_text("a cat", "9:16", 8, False) == "Generate a short video: a cat Aspect ratio 9:16. Duration: about 8 seconds."
    assert P.video_text("a cat", None, None, True).startswith("Animate the attached image into a short video")

    from museapi.jobs import build_request
    try:
        build_request("chat", {"messages": [{"role": "user", "content": "   "}]})
    except errors.RequestError:
        pass
    else:
        raise AssertionError("空内容应当报请求错误")
    try:
        build_request("chat", {"messages": [{"role": "user", "content": [{"type": "file", "file_id": "x"}]}]})
    except errors.RequestError:
        pass
    else:
        raise AssertionError("file_id 应当报请求错误")


# ════════════════════════ 对外接口 ════════════════════════


@case
def models_and_authentication():
    with Env() as env:
        client = env.client()
        assert client.get("/v1/models").status_code == 401
        assert client.get("/v1/models", headers={"Authorization": "Bearer msk_wrong"}).status_code == 401
        r = client.get("/v1/models", headers=env.key())
        assert r.status_code == 200 and [m["id"] for m in r.json()["data"]] == ["muse-chat", "muse-image", "muse-video"]


@case
def chat_non_stream_and_stream():
    with Env() as env:
        _add_account(env.db, "a@x.com")
        client, headers = env.client(), env.key()
        body = {"model": "gpt-4o", "messages": [{"role": "user", "content": "a cat on a sofa"}]}
        r = client.post("/v1/chat/completions", json=body, headers=headers)
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["choices"][0]["message"]["content"] == "hi there", data
        assert data["choices"][0]["finish_reason"] == "stop" and data["model"] == "gpt-4o"
        assert data["muse_conversation_id"]
        assert data["usage"]["total_tokens"] == 0
        jobs = [j for j in env.db.list_jobs() if j["kind"] == "chat"]
        assert len(jobs) == 1 and jobs[0]["state"] == "succeeded" and jobs[0]["account_email"] == "a@x.com"
        assert env.db.pool_account("a@x.com")["in_flight"] == 0
        sent = [x for x in env.gw.requests if x["path"] == "/chat/stream"][0]
        assert '"a cat on a sofa"' in sent["body"].decode("utf-8")

        r = client.post("/v1/chat/completions", json={**body, "stream": True, "model": "muse-chat"}, headers=headers)
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream"), r.text
        assert r.text.rstrip().endswith("data: [DONE]")
        events = _sse_payloads(r.text)
        assert events[0]["choices"][0]["delta"] == {"role": "assistant"}
        text = "".join(e["choices"][0]["delta"].get("content", "") for e in events[1:])
        assert text == "hi there", events
        assert events[-1]["choices"][0]["finish_reason"] == "stop"
        assert events[-1]["muse_conversation_id"]
        assert all(e["object"] == "chat.completion.chunk" for e in events)

        # 续聊：带上上一轮返回的会话编号
        r = client.post("/v1/chat/completions", json={**body, "conversation_id": data["muse_conversation_id"]}, headers=headers)
        assert r.status_code == 200 and r.json()["choices"][0]["message"]["content"] == "hi there", r.text

        assert client.post("/v1/chat/completions", json={"model": "muse-chat", "messages": []}, headers=headers).status_code == 400


@case
def images_url_and_base64():
    with Env() as env:
        _add_account(env.db, "a@x.com")
        client, headers = env.client(), env.key()
        r = client.post("/v1/images/generations", json={"prompt": "a red apple", "size": "1792x1024"}, headers=headers)
        assert r.status_code == 200, r.text
        url = r.json()["data"][0]["url"]
        assert "/v1/media/" in url and url.endswith(".png"), url
        path = url.split("/v1/", 1)[1]
        got = client.get("/v1/" + path, headers=headers)
        assert got.status_code == 200 and got.content == PNG, (got.status_code, len(got.content))
        assert client.get("/v1/" + path).status_code == 401
        key_value = headers["Authorization"][7:]
        assert client.get("/v1/" + path, params={"key": key_value}).status_code == 200
        sent = [x for x in env.gw.requests if x["path"] == "/chat/stream"][0]["body"].decode("utf-8")
        assert "Generate an image: a red apple" in sent and "Aspect ratio 16:9." in sent, sent

        r = client.post("/v1/images/generations",
                        json={"prompt": "a red apple", "response_format": "b64_json"}, headers=headers)
        assert r.status_code == 200 and base64.b64decode(r.json()["data"][0]["b64_json"]) == PNG
        assert client.post("/v1/images/generations", json={"prompt": "  "}, headers=headers).status_code == 400
        media = env.db.list_media(kind="image")
        assert len(media) == 2 and all(m["bytes"] == len(PNG) for m in media)


@case
def video_is_queued_and_polled():
    with Env() as env:
        _add_account(env.db, "a@x.com")
        client, headers = env.client(), env.key()
        r = client.post("/v1/videos", json={"prompt": "waves at sunset", "seconds": 6}, headers=headers)
        assert r.status_code == 202, r.text
        job = r.json()
        assert job["status"] in ("queued", "in_progress") and job["status_url"].endswith(f"/v1/videos/{job['id']}")
        deadline = time.time() + 15
        view = None
        while time.time() < deadline:
            view = client.get(f"/v1/videos/{job['id']}", headers=headers).json()
            if view["status"] == "completed":
                break
            time.sleep(0.1)
        assert view and view["status"] == "completed", view
        assert "/v1/media/" in view["video"]["url"] and view["video"]["url"].endswith(".mp4"), view
        assert client.get(f"/v1/videos/nope", headers=headers).status_code == 404
        sent = [x for x in env.gw.requests if x["path"] == "/chat/stream"][0]["body"].decode("utf-8")
        assert "Generate a short video: waves at sunset" in sent and "about 6 seconds" in sent, sent
        row = env.db.get_job(job["id"])
        assert row["state"] == "succeeded" and row["conversation_id"]


@case
def request_id_makes_retries_idempotent():
    with Env() as env:
        _add_account(env.db, "a@x.com")
        client, headers = env.client(), env.key()
        body = {"prompt": "same picture"}
        first = client.post("/v1/images/generations", json=body, headers={**headers, "X-Request-Id": "order-1"})
        second = client.post("/v1/images/generations", json=body, headers={**headers, "X-Request-Id": "order-1"})
        third = client.post("/v1/images/generations", json={**body, "request_id": "order-2"}, headers=headers)
        assert first.status_code == second.status_code == third.status_code == 200
        urls = {first.json()["data"][0]["url"], second.json()["data"][0]["url"], third.json()["data"][0]["url"]}
        assert len(urls) == 2, urls                            # 前两次是同一任务，第三次是新任务
        assert len([j for j in env.db.list_jobs() if j["kind"] == "image"]) == 2


@case
def missing_account_and_quota_signal():
    with Env() as env:
        client, headers = env.client(), env.key()
        r = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]}, headers=headers)
        assert r.status_code == 503 and r.json()["error"]["code"] == "no_account_available", r.text

        _add_account(env.db, "a@x.com")
        r = client.post("/v1/chat/completions",
                        json={"messages": [{"role": "user", "content": "please REFUSE this"}]}, headers=headers)
        assert r.status_code == 429, r.text
        assert r.json()["error"]["code"] == "muse_quota"
        row = env.db.pool_account("a@x.com")
        assert row["pool_state"] == "cooldown" and row["last_error_class"] == "quota" and row["in_flight"] == 0, row
        # 冷却中的账号不可用，于是后续请求提示没有可用账号
        r = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]}, headers=headers)
        assert r.status_code == 503, r.text
        assert env.db.pool_stats()["cooldown"] == 1


@case
def offline_mock_driver_end_to_end():
    from museapi.drivers.mock_driver import MockDriver
    from museapi import errors

    with Env() as env:
        mock = MockDriver(delay=0.2)
        env.jobs.JOBS.driver = mock
        _add_account(env.db, "m@x.com")          # 执行流程统一从账号池租用账号
        client, headers = env.client(), env.key()
        body = {"messages": [{"role": "user", "content": [
            {"type": "text", "text": "看图说话"},
            {"type": "image_url", "image_url": {"url": DATA_URL}}]}]}
        r = client.post("/v1/chat/completions", json=body, headers=headers)
        assert r.status_code == 200 and "1 张图片" in r.json()["choices"][0]["message"]["content"], r.text
        assert mock.calls[-1]["images"] == 1 and mock.calls[-1]["kind"] == "chat"
        r = client.post("/v1/images/generations", json={"prompt": "x"}, headers=headers)
        assert r.status_code == 200 and r.json()["data"][0]["url"].endswith(".png")
        r = client.post("/v1/chat/completions", json={"model": "muse-image", "messages": [{"role": "user", "content": "x"}]}, headers=headers)
        assert r.status_code == 200 and r.json()["images"] and r.json()["images"][0].endswith(".png")

        # 执行中取消
        r = client.post("/v1/videos", json={"prompt": "long clip"}, headers=headers)
        vid = r.json()["id"]
        time.sleep(0.05)
        assert client.post(f"/api/jobs/{vid}/cancel").status_code == 200
        deadline = time.time() + 5
        while time.time() < deadline and env.db.get_job(vid)["state"] not in ("cancelled", "succeeded"):
            time.sleep(0.05)
        assert env.db.get_job(vid)["state"] == "cancelled"

        # 模拟实现抛出的风控信号同样会调整账号状态
        mock.fail_with = errors.MuseSignalError("needs_login", "expired", 401)
        _add_account(env.db, "b@x.com")
        mock.name = "gateway-like"                       # 让提交前检查账号池
        r = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]}, headers=headers)
        assert r.status_code == 503 and env.db.pool_account("b@x.com")["pool_state"] == "invalid", r.text


# ════════════════════════ 管理接口 ════════════════════════


@case
def admin_endpoints():
    from museapi.keepalive import KEEPALIVE

    with Env() as env:
        _add_account(env.db, "a@x.com", "good")
        _add_account(env.db, "b@x.com", "sleepy")
        client = env.client()

        r = client.get("/api/pool")
        assert r.status_code == 200 and r.json()["stats"]["total"] == 2 and len(r.json()["items"]) == 2
        item = [x for x in r.json()["items"] if x["email"] == "a@x.com"][0]
        assert item["pool_state"] == "idle" and "cookies" not in item and "session_token" not in item

        r = client.post("/api/pool/renew", json={"email": "a@x.com"})
        assert r.status_code == 200 and r.json()["result"]["ok"] and "hatch_sess" in r.json()["result"]["rotated"], r.text
        assert env.db.pool_account("a@x.com")["last_renewed_at"]
        assert client.post("/api/pool/renew", json={"email": "nope@x.com"}).status_code == 404

        r = client.post("/api/pool/renew_all")
        assert r.status_code == 200 and r.json()["total"] == 1 and r.json()["ok_count"] == 1, r.text   # a 刚续过

        r = client.post("/api/pool/state", json={"email": "b@x.com", "state": "disabled"})
        assert r.status_code == 200 and r.json()["stats"]["disabled"] == 1
        assert client.post("/api/pool/state", json={"email": "b@x.com", "state": "weird"}).status_code == 400

        r = client.post("/api/pool/settings", json={"account_concurrency": 3, "keepalive_interval_s": 600, "api_workers": 4})
        assert r.status_code == 200 and r.json()["account_concurrency"] == 3 and r.json()["keepalive_interval_s"] == 600
        assert client.get("/api/pool/settings").json()["account_concurrency"] == 3
        assert client.post("/api/pool/settings", json={"account_concurrency": "x"}).status_code == 400

        r = client.get("/api/pool/keepalive")
        assert r.status_code == 200 and "running" in r.json()
        r = client.post("/api/pool/keepalive/run")
        assert r.status_code == 200 and r.json()["summary"]["total"] == 0, r.text     # 都刚续过，不到间隔

        r = client.post("/api/keys", json={"name": "项目A"})
        assert r.status_code == 200 and r.json()["key"].startswith("msk_")
        kid = r.json()["id"]
        named = [k for k in client.get("/api/keys").json()["items"] if k["name"] == "项目A"]
        assert len(named) == 1 and "key_sha256" not in named[0]
        assert client.delete(f"/api/keys/{kid}").status_code == 200
        named = [k for k in client.get("/api/keys").json()["items"] if k["name"] == "项目A"]
        assert named[0]["revoked_at"]
        assert client.delete(f"/api/keys/{kid}").status_code == 404

        r = client.post("/v1/images/generations", json={"prompt": "列表里能看到"}, headers=env.key("调用方"))
        assert r.status_code == 200, r.text
        listed = client.get("/api/jobs").json()
        assert listed["service"]["driver"] == "gateway"
        row = [j for j in listed["items"] if j["kind"] == "image"][0]
        assert row["prompt"].startswith("Generate an image: 列表里能看到") and row["account"] == "a@x.com", row
        assert client.get("/api/jobs?state=failed").status_code == 200
        assert client.get("/api/jobs/missing").status_code == 404

        env.db.insert_media("m1", "j1", "x.png", str(env.jobs.JOBS.media.root / "x.png"), "image/png", "image", 3, "p")
        (env.jobs.JOBS.media.root / "x.png").parent.mkdir(parents=True, exist_ok=True)
        (env.jobs.JOBS.media.root / "x.png").write_bytes(b"abc")
        names = [m["filename"] for m in client.get("/api/media").json()["items"]]
        assert "x.png" in names and any(n.endswith(".png") and n != "x.png" for n in names), names   # 手动插入的 + 刚才生成的
        assert client.delete("/api/media/x.png").status_code == 200
        assert client.delete("/api/media/x.png").status_code == 404
        assert not (env.jobs.JOBS.media.root / "x.png").exists()


if __name__ == "__main__":
    raise SystemExit(1 if helpers.run_cases(CASES, "任务与对外接口") else 0)
