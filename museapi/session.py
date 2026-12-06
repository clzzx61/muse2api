"""账号续期与唤醒。

Muse 的会话接口会在响应里轮换下发新的 Cookie，账号池必须把它们收回来继续用，
否则账号会在旧 Cookie 过期后失效。这里用账号自己的 Cookie 和代理发请求，
保证与注册时的出口一致。

处理思路参考开源项目 muse2api（czg86389-hub，MIT）的续期实现，
请求方式改用本项目现有的连接库，以保持浏览器指纹一致。
"""

from __future__ import annotations

import email.utils
import json
import time
from typing import Callable, Optional
from urllib.parse import urlsplit

from curl_cffi import requests as cr

from musepy.client import CHROME142_UA, normalize_proxy
from musepy.gateway import upstream as U

ACCEPT_LANGUAGE = "ja,en-US;q=0.9,en;q=0.8"

# 默认的站点地址。运行时读取，离线测试会把它指向本机模拟服务。
DEFAULT_BASE = U.SITE


# ════════════════════════ 会话与请求 ════════════════════════


def _host(base: str) -> str:
    return urlsplit(base).hostname or ""


def _headers(base: str, extra: Optional[dict] = None) -> dict:
    h = {
        **CHROME142_UA,
        "accept": "*/*",
        "accept-language": ACCEPT_LANGUAGE,
        "origin": base,
        "referer": base + "/",
        "sec-fetch-site": "same-origin",
        "sec-fetch-mode": "cors",
        "sec-fetch-dest": "empty",
    }
    if extra:
        h.update(extra)
    return h


def _json_headers(base: str, extra: Optional[dict] = None) -> dict:
    return _headers(base, {"content-type": "application/json", **(extra or {})})


def open_account_session(acc: dict, base: Optional[str] = None, impersonate: str = "chrome142",
                         timeout: float = 15.0) -> cr.Session:
    """用账号自己的代理和 Cookie 建立会话。没有代理时显式禁用系统代理，绝不回落直连。"""
    base = (base or DEFAULT_BASE).rstrip("/")
    px = normalize_proxy(acc.get("proxy"))
    s = cr.Session(
        impersonate=impersonate,
        default_headers=False,
        proxies={"http": px, "https": px} if px else {"http": "", "https": ""},
        timeout=timeout,
    )
    s.trust_env = False
    host = _host(base)
    for name, value in (acc.get("cookies") or {}).items():
        if value:
            s.cookies.set(name, str(value), domain=host, path="/")
    return s


def _json_body(resp) -> dict:
    try:
        data = resp.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _cookie_header_values(resp) -> list[str]:
    """取出响应里全部 Set-Cookie（同名头会有多条）。"""
    headers = resp.headers
    for key in ("set-cookie", "Set-Cookie"):
        try:
            vals = headers.get_list(key)
        except Exception:
            vals = None
        if vals:
            return list(vals)
    try:
        return [v for k, v in headers.items() if k.lower() == "set-cookie"]
    except Exception:
        return []


def _expires_ts(value: str) -> Optional[int]:
    try:
        dt = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if dt is None:
        return None
    try:
        return int(dt.timestamp())
    except (OverflowError, OSError, ValueError):
        return None


def harvest_cookies(resp, cookies: dict, expires: dict, now: Optional[float] = None) -> int:
    """把响应下发的 Cookie 合并进 cookies / expires，返回有变化的条数。

    值为空的 Cookie 视为服务端清除，从账号里移除。
    """
    changed = 0
    now = time.time() if now is None else now
    for raw in _cookie_header_values(resp):
        head, _, rest = raw.partition(";")
        name, sep, value = head.strip().partition("=")
        if not sep or not name:
            continue
        value = value.strip()
        if value:
            if cookies.get(name) != value:
                changed += 1
            cookies[name] = value
        elif name in cookies:
            cookies.pop(name, None)
            changed += 1
        for attr in rest.split(";"):
            k, _, v = attr.strip().partition("=")
            k = k.strip().lower()
            v = v.strip()
            if k == "expires" and v:
                ts = _expires_ts(v)
                if ts:
                    expires[name] = ts
            elif k == "max-age" and v:
                try:
                    expires[name] = int(now + float(v))
                except ValueError:
                    pass
    return changed


def read_session(s: cr.Session, base: Optional[str] = None, timeout: float = 15.0) -> tuple[int, dict]:
    """读取会话状态。返回 (状态码, 响应 JSON)。"""
    base = base or DEFAULT_BASE
    r = s.get(
        base + U.SESSION_PATH + "?vm_state=live",
        headers=_headers(base, {"x-app-id": U.APP_ID}),
        timeout=timeout,
    )
    return r.status_code, _json_body(r)


def wake_vm(s: cr.Session, base: str, vm_id: str, *, max_wait_s: float = U.VM_WAKE_WAIT_S,
            retry_s: float = U.VM_WAKE_RETRY_S, poll_s: float = U.VM_WAKE_POLL_S,
            sleep: Callable[[float], None] = time.sleep,
            clock: Callable[[], float] = time.monotonic) -> Optional[dict]:
    """唤醒云端工作区并确认启动：定期重发唤醒请求，两次之间查询会话状态。

    返回确认已运行时的会话信息；超时仍未运行返回 None。
    """
    t0 = clock()
    retry = 0
    last_wake = -1e9
    info: dict = {}
    while clock() - t0 < max_wait_s:
        if clock() - last_wake >= retry_s:
            last_wake = clock()
            try:
                s.post(
                    base + U.VM_WAKE_PATH,
                    headers=_json_headers(base),
                    data=json.dumps({"vm_id": vm_id, "retry_count": retry}, separators=(",", ":")),
                    timeout=8,
                )
            except Exception:
                pass
            retry += 1
        sleep(poll_s)
        try:
            _, info = read_session(s, base)
        except Exception:
            info = {}
        if U.vm_running(info.get("vm_state")):
            return info
    return None


# ════════════════════════ 续期 ════════════════════════


def renew_account(acc: dict, *, base: Optional[str] = None, wake: bool = True, impersonate: str = "chrome142",
                  timeout: float = 15.0, sleep: Callable[[float], None] = time.sleep,
                  clock: Callable[[], float] = time.monotonic) -> dict:
    """对一个账号做一次续期。

    返回：
      ok            会话有效且已分配工作区
      cookies       本次响应下发的新 Cookie（只含发生变化的）
      cookie_expires  对应的过期时间
      vm_id / vm_state  云端工作区
      error_class   失败分类：invalid 会话失效 | forbidden 访问被拒 | quota 频率受限 |
                    session_unassigned 未分配工作区 | network 网络错误 | error 其他
      message       说明

    访问被拒不等于会话失效，不能据此把账号标记为不可用。
    """
    out = {
        "ok": False, "cookies": {}, "cookie_expires": {},
        "vm_id": "", "vm_state": "", "wake_ok": False, "error_class": "", "message": "",
    }
    cookies, expires = out["cookies"], out["cookie_expires"]
    base = base or DEFAULT_BASE
    s = open_account_session(acc, base, impersonate, timeout)
    try:
        try:
            resp = s.get(
                base + U.SESSION_PATH + "?vm_state=live",
                headers=_headers(base, {"x-app-id": U.APP_ID}),
                timeout=timeout,
            )
        except Exception as exc:
            out["error_class"] = "network"
            out["message"] = f"会话接口请求失败 ({type(exc).__name__})"
            return out
        status = resp.status_code
        info = _json_body(resp)
        harvest_cookies(resp, cookies, expires)

        if status == 401:
            out["error_class"] = "invalid"
            out["message"] = "会话失效 (401)"
            return out
        if status == 403:
            out["error_class"] = "forbidden"
            out["message"] = "访问被拒 (403)，不能据此判定会话失效"
            return out
        if status == 429:
            out["error_class"] = "quota"
            out["message"] = "请求过于频繁 (429)"
            return out
        if status != 200 or not info:
            out["error_class"] = "error"
            out["message"] = f"会话接口 HTTP {status}"
            return out

        vm_id = str(U.pick(info, *U.VM_ID_KEYS, default=acc.get("vm_id") or "") or "")
        vm_state = U.pick(info, *U.VM_STATE_KEYS, default="")
        out["vm_id"], out["vm_state"] = vm_id, str(vm_state or "")
        if info.get("status") != "assigned":
            out["error_class"] = "session_unassigned"
            out["message"] = f"会话未分配工作区 (status={info.get('status')})，已保留新下发的 Cookie"
            return out

        if wake and vm_id and vm_state != U.VM_DISABLED:
            if U.vm_running(vm_state):
                out["wake_ok"] = True
            else:
                woke = wake_vm(s, base, vm_id, sleep=sleep, clock=clock)
                if woke:
                    out["wake_ok"] = True
                    out["vm_state"] = str(U.pick(woke, *U.VM_STATE_KEYS, default="") or "")
        out["ok"] = True
        return out
    finally:
        try:
            s.close()
        except Exception:
            pass


FORBIDDEN_COOLDOWN_S = 15 * 60   # 访问被拒 / 其他错误后的冷却时间
UNASSIGNED_COOLDOWN_S = 30 * 60  # 未分配工作区后的冷却时间


def renew_and_store(acc: dict, **kwargs) -> dict:
    """续期并把结果写回账号池，返回带 email 的结果。"""
    from webui import db

    kwargs.setdefault("impersonate", acc.get("impersonate") or "chrome142")
    res = renew_account(acc, **kwargs)
    email = (acc.get("email") or "").strip().lower()
    cooldown = UNASSIGNED_COOLDOWN_S if res["error_class"] == "session_unassigned" else FORBIDDEN_COOLDOWN_S
    db.pool_update_session(
        email, res["cookies"], res["cookie_expires"],
        ok=res["ok"], vm_id=res["vm_id"], vm_state=res["vm_state"],
        note=res["message"], error_class=res["error_class"], cooldown_s=cooldown,
    )
    res["email"] = email
    return res


def renew_email(email: str, **kwargs) -> Optional[dict]:
    """按邮箱取出账号并续期；账号不存在返回 None。"""
    from webui import db

    acc = db.pool_account(email)
    if not acc:
        return None
    return renew_and_store(acc, **kwargs)
