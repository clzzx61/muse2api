"""后台定时续期：按设定间隔，给有会话的账号刷新 Cookie 并唤醒工作区。

只处理数据库里已有会话的账号；没有任何账号时不发任何请求。
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable

from webui import db

logger = logging.getLogger("museapi.keepalive")


class KeepaliveWorker:
    """一个后台线程，每隔一段时间检查是否有账号需要续期。"""

    CHECK_INTERVAL_S = 30

    def __init__(self, renew_fn: Callable[[dict], dict] | None = None):
        self._renew_fn = renew_fn
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_run: float | None = None
        self._last_summary: dict = {}

    def _renew(self, acc: dict) -> dict:
        if self._renew_fn is not None:
            return self._renew_fn(acc)
        from .session import renew_and_store

        return renew_and_store(acc)

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="muse-keepalive", daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        with self._lock:
            thread = self._thread
            self._thread = None
        if thread and thread.is_alive():
            thread.join(timeout=timeout)

    @property
    def running(self) -> bool:
        thread = self._thread
        return bool(thread and thread.is_alive())

    def _loop(self) -> None:
        while not self._stop.wait(self.CHECK_INTERVAL_S):
            try:
                self.run_due()
            except Exception:
                logger.exception("定时续期检查出错")

    def run_due(self) -> dict:
        """给所有到期账号续期一次，返回汇总。只续期，不唤醒停用的账号。"""
        interval = db.pool_settings()["keepalive_interval_s"]
        due = db.pool_due_for_renewal(interval)
        summary = {"checked_at": time.time(), "total": len(due), "ok": 0, "failed": 0, "results": []}
        for acc in due:
            if self._stop.is_set():
                break
            try:
                res = self._renew(acc)
            except Exception as exc:
                res = {"ok": False, "error_class": "error", "message": str(exc)[:200],
                       "email": acc.get("email", "")}
            summary["ok" if res.get("ok") else "failed"] += 1
            summary["results"].append({
                "email": res.get("email", acc.get("email", "")),
                "ok": bool(res.get("ok")),
                "error_class": res.get("error_class", ""),
                "message": (res.get("message") or "")[:200],
            })
        with self._lock:
            self._last_run = summary["checked_at"]
            self._last_summary = summary
        return summary

    def status(self) -> dict:
        with self._lock:
            return {
                "running": self.running,
                "last_run": self._last_run,
                "last_summary": self._last_summary,
                **db.pool_settings(),
            }


KEEPALIVE = KeepaliveWorker()
