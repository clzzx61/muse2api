"""任务队列：接收对外接口提交的任务，从账号池租用账号执行，保存结果文件。

对话请求在调用方等待期间直接执行（流式时边生成边返回）；
生图请求同步等待结果；生视频请求进入队列，由后台线程执行，调用方轮询状态。
"""

from __future__ import annotations

import json
import os
import queue
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Optional

from webui import db

from . import errors, prompt as P
from .drivers.base import Driver, TurnRequest, TurnResult
from .pool import leased_account

MEDIA_DIR = Path(__file__).resolve().parents[1] / "webui" / "media"
REQUEUE_LIMIT = 3            # 暂时没有可用账号时，任务最多重新排队的次数
REQUEUE_DELAY_S = 5.0
_EXT_BY_MIME = {
    "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif",
    "video/mp4": ".mp4", "video/webm": ".webm",
}


def _now() -> float:
    return time.time()


def _ext(name: str, mime: str) -> str:
    suffix = Path(name or "").suffix.lower()
    if suffix and len(suffix) <= 8 and suffix.isascii() and suffix[1:].isalnum():
        return suffix
    return _EXT_BY_MIME.get((mime or "").split(";")[0].strip().lower(), ".bin")


class MediaStore:
    """结果文件保存在项目内的媒体目录，记录写进数据库。"""

    def __init__(self, root: Path = MEDIA_DIR):
        self.root = root

    def ensure(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)

    def store(self, job_id: str, index: int, item: dict, prompt: str = "") -> dict:
        self.ensure()
        data = item.get("bytes") or b""
        mime = item.get("mime") or "application/octet-stream"
        kind = "video" if mime.startswith("video/") else "image" if mime.startswith("image/") else "file"
        ext = _ext(item.get("name") or "", mime)
        filename = f"{job_id[:12]}-{index}{ext}"
        path = self.root / filename
        if path.exists():
            filename = f"{job_id[:12]}-{index}-{uuid.uuid4().hex[:4]}{ext}"
            path = self.root / filename
        path.write_bytes(data)
        db.insert_media(uuid.uuid4().hex, job_id, filename, str(path), mime, kind, len(data), prompt)
        return {"filename": filename, "url": f"/v1/media/{filename}", "mime": mime, "bytes": len(data)}

    def path_of(self, filename: str) -> Optional[Path]:
        row = db.get_media(filename)
        if not row:
            return None
        path = Path(row["path"])
        return path if path.is_file() else None

    def delete(self, filename: str) -> bool:
        row = db.delete_media(filename)
        if not row:
            return False
        try:
            Path(row["path"]).unlink(missing_ok=True)
        except OSError:
            pass
        return True


def build_request(kind: str, params: dict) -> TurnRequest:
    """把接口参数转换成对接层的请求。"""
    fl = P.flatten_messages(params.get("messages") or [], params.get("prompt"))
    if not fl.prompt and not fl.images and not fl.files:
        raise errors.RequestError("prompt 与 messages 至少提供一个，且不能为空")
    size = params.get("size")
    has_ref = bool(fl.images) or bool(fl.files)
    if kind == "chat":
        text = P.chat_text(fl.prompt)
    elif kind == "image":
        text = P.image_text(fl.prompt, size, has_ref)
    else:
        text = P.video_text(fl.prompt, size, params.get("seconds"), has_ref)
    return TurnRequest(kind=kind, text=text, images=fl.images, files=fl.files,
                       conversation_id=str(params.get("conversation_id") or ""),
                       stream=bool(params.get("stream")))


def job_view(job: Optional[dict]) -> Optional[dict]:
    """任务的对外形态：解析结果，列出文件，不带内部字段。"""
    if not job:
        return None
    result = {}
    if job.get("result_json"):
        try:
            result = json.loads(job["result_json"])
        except ValueError:
            result = {}
    return {
        "id": job["id"],
        "object": "job",
        "kind": job["kind"],
        "state": job["state"],
        "model": job.get("model") or "",
        "prompt": (job.get("prompt") or "")[:300],
        "account": job.get("account_email") or "",
        "conversation_id": job.get("conversation_id") or "",
        "error_class": job.get("error_class") or "",
        "error": job.get("error") or "",
        "result": result,
        "files": db.job_files(job["id"]),
        "created_at": job.get("created_at"),
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
    }


def http_status_for(exc: Exception) -> int:
    """异常对应的 HTTP 状态码。"""
    if isinstance(exc, errors.RequestError):
        return 400
    if isinstance(exc, errors.NoAccountAvailable):
        return 503
    if isinstance(exc, errors.JobCancelled):
        return 409
    if isinstance(exc, errors.MuseSignalError):
        return 429 if exc.signal == "quota" else 503
    if isinstance(exc, errors.UpstreamError):
        return 409 if exc.cls == "DUPLICATE_REQUEST" else 502
    return 500


def error_body(exc: Exception) -> dict:
    if isinstance(exc, errors.MuseSignalError):
        code = f"muse_{exc.signal}"
    elif isinstance(exc, errors.UpstreamError):
        code = (exc.cls or "upstream_error").lower()
    elif isinstance(exc, errors.RequestError):
        code = "invalid_request"
    elif isinstance(exc, errors.NoAccountAvailable):
        code = "no_account_available"
    elif isinstance(exc, errors.JobCancelled):
        code = "cancelled"
    else:
        code = "internal_error"
    return {"error": {"message": str(exc)[:300], "type": type(exc).__name__, "code": code}}


class JobManager:
    """任务队列与执行器。"""

    def __init__(self, driver: Driver, media: Optional[MediaStore] = None, workers: int = 2):
        self.driver = driver
        self.media = media or MediaStore()
        self.workers = max(1, int(workers))
        self._queue: queue.Queue = queue.Queue()
        self._cancels: dict[str, threading.Event] = {}
        self._requeues: dict[str, int] = {}
        self._lock = threading.Lock()
        self._threads: list[threading.Thread] = []
        self._stopping = threading.Event()

    # ── 生命周期 ──

    def start(self) -> None:
        if self._threads:
            return
        self._stopping.clear()
        for i in range(self.workers):
            t = threading.Thread(target=self._worker, name=f"muse-job-{i}", daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self, timeout: float = 5.0) -> None:
        self._stopping.set()
        for _ in self._threads:
            self._queue.put(None)
        for t in self._threads:
            t.join(timeout=timeout)
        self._threads = []

    @property
    def running(self) -> bool:
        return any(t.is_alive() for t in self._threads)

    def status(self) -> dict:
        return {"driver": self.driver.name, "workers": self.workers, "running": self.running,
                "queued": self._queue.qsize()}

    # ── 提交 ──

    def _require_account(self) -> None:
        """提交前确认账号池里有可用的账号；模拟实现不需要账号。"""
        if self.driver.name == "mock":
            return
        stats = db.pool_stats()
        if stats["total"] == 0 or stats["idle"] == 0:
            raise errors.NoAccountAvailable(
                "账号池里没有可用的账号（总数 %d，可用 %d）" % (stats["total"], stats["idle"]))

    def _create(self, kind: str, params: dict, key_id: str, request_id: str) -> dict:
        model = str(params.get("model") or "")
        model_id, _kind = P.resolve_model(model)
        req = build_request(kind, params)
        return db.create_job(uuid.uuid4().hex[:16], kind, model=model_id, prompt=req.text[:500],
                             params=params, request_id=request_id, api_key_id=key_id)

    def submit(self, kind: str, params: dict, key_id: str = "", request_id: str = "") -> dict:
        """提交一个排队执行的任务。同一密钥带相同请求编号重复提交时返回原任务。"""
        self._require_account()
        row = self._create(kind, params, key_id, request_id)
        if not row["reused"]:
            with self._lock:
                self._cancels[row["id"]] = threading.Event()
            self._queue.put(row["id"])
        return job_view(row)

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            event = self._cancels.get(job_id)
        job = db.get_job(job_id)
        if not job or job["state"] not in ("queued", "running"):
            return False
        if event is not None:
            event.set()
        if job["state"] == "queued":
            db.update_job(job_id, state="cancelled", finished_at=_now(),
                          error_class="cancelled", error="已取消")
        return True

    def get(self, job_id: str) -> Optional[dict]:
        return job_view(db.get_job(job_id))

    # ── 同步执行（对话、生图）──

    def run_now(self, kind: str, params: dict, key_id: str = "", request_id: str = ""
                ) -> tuple[dict, TurnResult]:
        """在当前线程执行并等待结果，同时留下一条任务记录。

        同一密钥带相同请求编号再次提交时，直接返回已有任务的结果，不重复执行。
        """
        self._require_account()
        row = self._create(kind, params, key_id, request_id)
        if row.get("reused"):
            return row, self._stored_result(row)
        job_id = row["id"]
        cancel = threading.Event()
        req = build_request(kind, json.loads(row["params_json"]))
        db.update_job(job_id, state="running", started_at=_now())
        try:
            result = self._execute(job_id, req, cancel)
        except Exception as exc:
            self._finish_error(job_id, exc)
            raise
        return row, result

    def _stored_result(self, row: dict) -> TurnResult:
        """已执行过的任务：取出保存的结果；仍在处理中则说明情况。"""
        if row.get("state") == "succeeded":
            result = {}
            if row.get("result_json"):
                try:
                    result = json.loads(row["result_json"])
                except ValueError:
                    result = {}
            return TurnResult(text=result.get("text") or "", conversation_id=row.get("conversation_id") or "")
        raise errors.UpstreamError("相同的请求编号已在处理中，请稍后用任务编号查询结果", "DUPLICATE_REQUEST")

    def stream_chat(self, params: dict, key_id: str = "", request_id: str = ""):
        """流式对话：生成器逐段产出新增的文字，最后产出完整结果或异常。"""
        self._require_account()
        row = self._create("chat", params, key_id, request_id)
        if row.get("reused"):
            # 相同请求编号的任务已存在：流式接口无法回放，说明情况并停止，绝不重复发送
            raise errors.UpstreamError("相同的请求编号已提交过，请勿重复提交", "DUPLICATE_REQUEST")
        job_id = row["id"]
        req = build_request("chat", json.loads(row["params_json"]))
        req.stream = True
        out: queue.Queue = queue.Queue()

        def work() -> None:
            db.update_job(job_id, state="running", started_at=_now())
            try:
                result = self._execute(job_id, req, threading.Event(), on_delta=out.put)
            except Exception as exc:
                self._finish_error(job_id, exc)
                out.put(exc)
            else:
                out.put(result)

        threading.Thread(target=work, name=f"muse-chat-{job_id[:6]}", daemon=True).start()
        while True:
            item = out.get()
            if isinstance(item, str):
                yield item
                continue
            if isinstance(item, BaseException):
                raise item
            yield item
            return

    # ── 内部 ──

    def _execute(self, job_id: str, req: TurnRequest, cancel: threading.Event,
                 on_delta: Optional[Callable[[str], None]] = None) -> TurnResult:
        params = {}
        job = db.get_job(job_id) or {}
        try:
            params = json.loads(job.get("params_json") or "{}")
        except ValueError:
            params = {}
        with leased_account(prefer_email=str(params.get("account") or "")) as leased:
            db.update_job(job_id, account_email=leased.email)
            # 租用得到的是数据库原始行；这里取出解析好的 Cookie、代理与指纹给对接层使用
            account = db.pool_account(leased.email) or leased.account
            result = self.driver.run_turn(account, req, cancel, on_delta)
        outputs = [self.media.store(job_id, i + 1, f, job.get("prompt") or "")
                   for i, f in enumerate(result.files)]
        db.update_job(job_id, state="succeeded", conversation_id=result.conversation_id,
                      result_json=json.dumps({"text": result.text, "outputs": outputs},
                                             ensure_ascii=False),
                      finished_at=_now())
        return result

    def _finish_error(self, job_id: str, exc: Exception) -> None:
        if isinstance(exc, errors.JobCancelled):
            db.update_job(job_id, state="cancelled", error_class="cancelled",
                          error="已取消", finished_at=_now())
        else:
            cls = getattr(exc, "cls", None) or type(exc).__name__
            db.update_job(job_id, state="failed", error_class=str(cls)[:60],
                          error=str(exc)[:500], finished_at=_now())

    def _worker(self) -> None:
        while True:
            job_id = self._queue.get()
            if job_id is None or self._stopping.is_set():
                return
            try:
                self._run_queued(job_id)
            except Exception:
                pass
            finally:
                with self._lock:
                    self._cancels.pop(job_id, None)
                    self._requeues.pop(job_id, None)

    def _run_queued(self, job_id: str) -> None:
        job = db.get_job(job_id)
        if not job or job["state"] != "queued":
            return
        with self._lock:
            cancel = self._cancels.setdefault(job_id, threading.Event())
        db.update_job(job_id, state="running", started_at=_now())
        try:
            req = build_request(job["kind"], json.loads(job["params_json"] or "{}"))
            self._execute(job_id, req, cancel)
        except errors.JobCancelled as exc:
            self._finish_error(job_id, exc)
        except errors.NoAccountAvailable:
            with self._lock:
                n = self._requeues.get(job_id, 0) + 1
                self._requeues[job_id] = n
            if n <= REQUEUE_LIMIT and not self._stopping.is_set():
                db.update_job(job_id, state="queued", started_at=None)
                if self._stopping.wait(REQUEUE_DELAY_S * n):
                    return
                self._queue.put(job_id)
                return
            db.update_job(job_id, state="failed", error_class="NO_ACCOUNT_AVAILABLE",
                          error="账号池里没有可用的账号", finished_at=_now())
        except Exception as exc:
            self._finish_error(job_id, exc)


def default_driver() -> Driver:
    """默认使用直连实现；设置环境变量 MUSEAPI_DRIVER=mock 可切换为离线模拟。"""
    if os.environ.get("MUSEAPI_DRIVER", "").strip().lower() == "mock":
        from .drivers.mock_driver import MockDriver
        return MockDriver()
    from .drivers.gateway_driver import GatewayDriver
    return GatewayDriver()


def default_workers() -> int:
    try:
        return max(1, min(16, int(db.get_setting("api_workers", "2") or 2)))
    except ValueError:
        return 2


JOBS = JobManager(default_driver(), workers=default_workers())
