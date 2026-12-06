"""对外接口的密钥校验。"""

from __future__ import annotations

from typing import Optional

from fastapi import Header, HTTPException

from webui import db


def authenticate(authorization: Optional[str] = Header(default=None)) -> dict:
    """从请求头 Authorization: Bearer <密钥> 校验，返回密钥信息。"""
    token = (authorization or "").strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    info = db.check_api_key(token) if token else None
    if not info:
        raise HTTPException(status_code=401, detail={
            "error": {"message": "无效的 API 密钥", "type": "authentication_error", "code": "invalid_api_key"}})
    return info
