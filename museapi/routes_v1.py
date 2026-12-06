"""OpenAI 兼容的对外接口，供其他项目调用。

    GET  /v1/models
    POST /v1/chat/completions        对话（支持流式）
    POST /v1/images/generations      生图
    POST /v1/videos                  创建生视频任务（异步）
    GET  /v1/videos/{id}             查询生视频任务
    GET  /v1/media/{filename}        读取结果文件

鉴权：请求头 Authorization: Bearer <密钥>。读取文件时也可用 ?key=<密钥>。
防重复：请求头 X-Request-Id 或请求体 request_id，同一密钥相同编号只执行一次。
"""

from __future__ import annotations

import base64
import json
import logging
import time
import uuid
from typing import Optional

from fastapi import APIRouter, Body, Depends, Header, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from webui import db

from . import errors, prompt as P
from .jobs import JOBS, error_body, http_status_for, job_view
from .keys import authenticate

router = APIRouter(prefix="/v1", tags=["muse2api"])

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"}


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _fail(exc: Exception) -> JSONResponse:
    # 记录完整堆栈便于排查；响应里只返回简要说明
    logging.getLogger("museapi.v1").error("请求失败: %s", exc, exc_info=exc)
    return JSONResponse(status_code=http_status_for(exc), content=error_body(exc))


def _request_id(request: Request, body: dict) -> str:
    return (request.headers.get("x-request-id") or body.get("request_id") or "").strip()[:120]


def _base_url(request: Request) -> str:
    """服务对外的根地址（不含 /v1）。"""
    return str(request.base_url).rstrip("/")


@router.get("/models")
def models(key: dict = Depends(authenticate)):
    return {"object": "list", "data": P.MODELS}


@router.post("/chat/completions")
def chat_completions(request: Request, body: dict = Body(...), key: dict = Depends(authenticate)):
    model_id, kind = P.resolve_model(body.get("model"))
    request_id = _request_id(request, body)
    try:
        if body.get("stream"):
            gen = JOBS.stream_chat(body, key["id"], request_id)
            return StreamingResponse(_chat_stream(gen, model_id), media_type="text/event-stream",
                                     headers=SSE_HEADERS)
        row, result = JOBS.run_now(kind, body, key["id"], request_id)
        base = _base_url(request)
        data = {
            "id": "chatcmpl-" + uuid.uuid4().hex[:24],
            "object": "chat.completion",
            "created": int(time.time()),
            "model": body.get("model") or model_id,
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": result.text}}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            "muse_conversation_id": result.conversation_id,
        }
        outputs = _outputs(row["id"])
        if outputs:
            data["images"] = [_media_url(base, o) for o in outputs]
        return JSONResponse(data)
    except Exception as exc:
        return _fail(exc)


def _chat_stream(gen, model_id: str):
    chunk_id = "chatcmpl-" + uuid.uuid4().hex[:24]
    created = int(time.time())

    def chunk(delta: dict, finish: Optional[str] = None, **extra) -> str:
        return _sse({"id": chunk_id, "object": "chat.completion.chunk", "created": created,
                     "model": model_id, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
                     **extra})

    yield chunk({"role": "assistant"})
    final = None
    try:
        for item in gen:
            if isinstance(item, str):
                yield chunk({"content": item})
            else:
                final = item
    except Exception as exc:
        yield _sse({"error": error_body(exc)})
        yield "data: [DONE]\n\n"
        return
    extra = {"muse_conversation_id": final.conversation_id} if final is not None else {}
    yield chunk({}, "stop", **extra)
    yield "data: [DONE]\n\n"


def _media_url(base: str, output: dict) -> str:
    return base + output["url"]       # output["url"] 形如 /v1/media/<文件名>


@router.post("/images/generations")
def images_generations(request: Request, body: dict = Body(...), key: dict = Depends(authenticate)):
    prompt = (body.get("prompt") or "").strip()
    if not prompt:
        return _fail(errors.RequestError("prompt 不能为空"))
    try:
        count = max(1, min(4, int(body.get("n") or 1)))
    except (TypeError, ValueError):
        count = 1
    request_id = _request_id(request, body)
    as_b64 = (body.get("response_format") or "url") == "b64_json"
    base = _base_url(request)
    data = []
    try:
        for i in range(count):
            rid = f"{request_id}#{i + 1}" if request_id else ""
            params = dict(body)
            params.pop("n", None)
            row, result = JOBS.run_now("image", params, key["id"], rid)
            for output in _outputs(row["id"]):
                if as_b64:
                    path = JOBS.media.path_of(output["filename"])
                    raw = path.read_bytes() if path else b""
                    data.append({"b64_json": base64.b64encode(raw).decode("ascii")})
                else:
                    data.append({"url": _media_url(base, output), "revised_prompt": None})
    except Exception as exc:
        return _fail(exc)
    return {"created": int(time.time()), "data": data}


def _outputs(job_id: str) -> list[dict]:
    job = job_view(db.get_job(job_id)) or {}
    return (job.get("result") or {}).get("outputs") or []


@router.post("/videos")
def create_video(request: Request, body: dict = Body(...), key: dict = Depends(authenticate)):
    if not (body.get("prompt") or "").strip():
        return _fail(errors.RequestError("prompt 不能为空"))
    try:
        view = JOBS.submit("video", body, key["id"], _request_id(request, body))
    except Exception as exc:
        return _fail(exc)
    return JSONResponse({"id": view["id"], "object": "video", "status": _video_status(view["state"]),
                         "status_url": f"{_base_url(request)}/v1/videos/{view['id']}",
                         "created_at": view["created_at"]}, status_code=202)


def _video_status(state: str) -> str:
    return {"queued": "queued", "running": "in_progress", "succeeded": "completed",
            "failed": "failed", "cancelled": "cancelled"}.get(state, state)


@router.get("/videos/{job_id}")
def get_video(job_id: str, request: Request, key: dict = Depends(authenticate)):
    view = JOBS.get(job_id)
    if not view or view["kind"] != "video":
        return JSONResponse(status_code=404, content={"error": {"message": "任务不存在", "code": "not_found"}})
    out = {"id": view["id"], "object": "video", "status": _video_status(view["state"]),
           "created_at": view["created_at"], "finished_at": view["finished_at"]}
    if view["state"] == "succeeded":
        base = _base_url(request)
        outputs = (view.get("result") or {}).get("outputs") or []
        out["video"] = {"url": _media_url(base, outputs[0])} if outputs else None
    elif view["state"] in ("failed", "cancelled"):
        out["error"] = {"message": view["error"], "code": view["error_class"]}
    return out


@router.get("/media/{filename}")
def get_media(filename: str, key: Optional[str] = None,
              authorization: Optional[str] = Header(default=None)):
    token = key or ""
    if not token and authorization:
        token = authorization[7:].strip() if authorization.lower().startswith("bearer ") else authorization
    if not db.check_api_key(token or ""):
        return JSONResponse(status_code=401, content={"error": {"message": "无效的 API 密钥", "code": "invalid_api_key"}})
    path = JOBS.media.path_of(filename)
    if path is None:
        return JSONResponse(status_code=404, content={"error": {"message": "文件不存在", "code": "not_found"}})
    row = db.get_media(filename) or {}
    return FileResponse(str(path), media_type=row.get("mime") or "application/octet-stream",
                        filename=filename)
