"""管理界面使用的接口：账号池、定时续期、API 密钥、任务、媒体库、服务状态。"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Body, HTTPException

from webui import db

from . import errors
from .jobs import JOBS, job_view
from .keepalive import KEEPALIVE

logger = logging.getLogger("museapi.admin")
router = APIRouter(prefix="/api", tags=["muse2api-admin"])

_RENEW_SETTINGS = ("account_concurrency", "keepalive_interval_s")


def _renew_view(res: Optional[dict]) -> Optional[dict]:
    """续期结果给界面看：只给出哪些 Cookie 被更新及过期时间，不返回 Cookie 内容。"""
    if not res:
        return None
    return {
        "email": res.get("email", ""),
        "ok": bool(res.get("ok")),
        "error_class": res.get("error_class", ""),
        "message": (res.get("message") or "")[:200],
        "vm_id": res.get("vm_id", ""),
        "vm_state": res.get("vm_state", ""),
        "wake_ok": bool(res.get("wake_ok")),
        "rotated": sorted((res.get("cookies") or {}).keys()),
        "cookie_expires": res.get("cookie_expires") or {},
    }


# ════════════════════════ 账号池 ════════════════════════


@router.get("/pool")
def pool_list(limit: int = 500, offset: int = 0):
    return {"stats": db.pool_stats(), "items": db.pool_list(limit, offset)}


@router.post("/pool/renew")
def pool_renew(body: dict = Body(...)):
    from .session import renew_email

    email = str(body.get("email") or "").strip().lower()
    if not email:
        raise HTTPException(400, "email 不能为空")
    res = renew_email(email)
    if res is None:
        raise HTTPException(404, "账号不存在")
    return {"ok": True, "result": _renew_view(res), "stats": db.pool_stats()}


@router.post("/pool/renew_all")
def pool_renew_all():
    from .session import renew_and_store

    interval = db.pool_settings()["keepalive_interval_s"]
    results = []
    for acc in db.pool_due_for_renewal(interval, limit=500):
        try:
            results.append(_renew_view(renew_and_store(acc)))
        except Exception as exc:
            results.append({"email": acc.get("email", ""), "ok": False, "error_class": "error",
                            "message": str(exc)[:200]})
    return {"ok": True, "total": len(results),
            "ok_count": sum(1 for r in results if r.get("ok")), "results": results,
            "stats": db.pool_stats()}


@router.post("/pool/state")
def pool_state(body: dict = Body(...)):
    email = str(body.get("email") or "").strip().lower()
    state = str(body.get("state") or "").strip().lower()
    try:
        changed = db.pool_set_state(email, state, note="手动设置" if state == "disabled" else "")
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if not changed:
        raise HTTPException(404, "账号不存在")
    return {"ok": True, "email": email, "pool_state": state, "stats": db.pool_stats()}


@router.get("/pool/settings")
def pool_settings():
    return db.pool_settings()


@router.post("/pool/settings")
def pool_save_settings(body: dict = Body(...)):
    values = {}
    for key in _RENEW_SETTINGS:
        if key in body:
            try:
                values[key] = int(body[key])
            except (TypeError, ValueError):
                raise HTTPException(400, f"{key} 必须是整数")
    if "account_concurrency" in values:
        db.set_setting("pool_account_concurrency", max(1, min(20, values["account_concurrency"])))
    if "keepalive_interval_s" in values:
        db.set_setting("pool_keepalive_interval_s", max(60, values["keepalive_interval_s"]))
    if "api_workers" in body:
        try:
            db.set_setting("api_workers", max(1, min(16, int(body["api_workers"]))))
        except (TypeError, ValueError):
            raise HTTPException(400, "api_workers 必须是整数")
    return db.pool_settings()


# ════════════════════════ 定时续期 ════════════════════════


@router.get("/pool/keepalive")
def keepalive_status():
    return KEEPALIVE.status()


@router.post("/pool/keepalive/start")
def keepalive_start():
    KEEPALIVE.start()
    return KEEPALIVE.status()


@router.post("/pool/keepalive/stop")
def keepalive_stop():
    KEEPALIVE.stop()
    return KEEPALIVE.status()


@router.post("/pool/keepalive/run")
def keepalive_run():
    summary = KEEPALIVE.run_due()
    summary["results"] = [
        {**r, "message": (r.get("message") or "")[:200]} for r in summary.get("results", [])
    ]
    return {"summary": summary, "stats": db.pool_stats()}


# ════════════════════════ API 密钥 ════════════════════════


@router.get("/keys")
def keys_list():
    return {"items": db.list_api_keys()}


@router.post("/keys")
def keys_create(body: dict = Body(...)):
    kid, key = db.create_api_key(str(body.get("name") or "默认"))
    # 明文密钥只在这一次响应里出现，之后库里只有摘要
    return {"ok": True, "id": kid, "key": key, "items": db.list_api_keys()}


@router.delete("/keys/{kid}")
def keys_revoke(kid: str):
    if not db.revoke_api_key(kid):
        raise HTTPException(404, "密钥不存在或已停用")
    return {"ok": True, "items": db.list_api_keys()}


# ════════════════════════ 任务与媒体 ════════════════════════


@router.get("/jobs")
def jobs_list(limit: int = 50, offset: int = 0, state: str = ""):
    items = []
    for row in db.list_jobs(limit, offset, state):
        row["account"] = row.pop("account_email") or ""
        row["prompt"] = (row.get("prompt") or "")[:300]
        items.append(row)
    return {"items": items, "service": JOBS.status()}


@router.get("/jobs/{job_id}")
def jobs_get(job_id: str):
    view = job_view(db.get_job(job_id))
    if not view:
        raise HTTPException(404, "任务不存在")
    return view


@router.post("/jobs/{job_id}/cancel")
def jobs_cancel(job_id: str):
    return {"ok": JOBS.cancel(job_id), "job": job_view(db.get_job(job_id))}


@router.get("/media")
def media_list(limit: int = 60, offset: int = 0, kind: str = ""):
    return {"items": db.list_media(limit, offset, kind)}


@router.delete("/media/{filename}")
def media_delete(filename: str):
    if not JOBS.media.delete(filename):
        raise HTTPException(404, "文件不存在")
    return {"ok": True}


@router.get("/media/{filename}/content")
def media_content(filename: str):
    """管理界面预览用的文件读取（与界面同源，不需要密钥）。"""
    from fastapi.responses import FileResponse

    path = JOBS.media.path_of(filename)
    if path is None:
        raise HTTPException(404, "文件不存在")
    row = db.get_media(filename) or {}
    return FileResponse(str(path), media_type=row.get("mime") or "application/octet-stream", filename=filename)


@router.get("/service/status")
def service_status():
    return {"jobs": JOBS.status(), "pool": db.pool_stats(), "keepalive": KEEPALIVE.status()}


__all__ = ["router", "errors"]
