"""账号池调度：租用一个账号执行任务，结束后按结果归还。"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from webui import db

from . import errors

# 风控信号对应的账号处理：会话失效直接停用该账号，其余冷却一段时间后自动恢复可用
SIGNAL_OUTCOMES = {
    "needs_login": ("invalid", 0),
    "quota": ("cooldown", 3600),          # 额度用尽：一小时后再试
    "checkpoint": ("cooldown", 1800),     # 要求额外验证：半小时后再试
    "anomaly": ("cooldown", 6 * 3600),    # 判定异常：六小时后再试
}
TECH_COOLDOWN_S = 120                     # 技术性失败后的短暂冷却


class LeasedAccount:
    """一次租用。任务结束时必须调用 release，归还并发并更新账号状态。"""

    def __init__(self, account: dict):
        self.account = account
        self.email = account["email"]
        self._released = False

    def release(self, outcome: str = "ok", *, note: str = "", cooldown_s: float = 0,
                error_class: str = "") -> None:
        if self._released:
            return
        self._released = True
        db.pool_release(self.email, outcome, note=note, cooldown_s=cooldown_s, error_class=error_class)


@contextmanager
def leased_account(prefer_email: str = "") -> Iterator[LeasedAccount]:
    """租用一个可用账号执行一段工作。

    正常结束恢复可用；Muse 的风控信号按 SIGNAL_OUTCOMES 处理；技术性失败短暂冷却。
    没有可用账号时抛出 NoAccountAvailable。
    """
    max_per_account = db.pool_settings()["account_concurrency"]
    acc = db.pool_lease(max_per_account, prefer_email)
    if not acc:
        raise errors.NoAccountAvailable("账号池里没有可用的账号")
    leased = LeasedAccount(acc)
    try:
        yield leased
    except errors.MuseSignalError as exc:
        outcome, cooldown = SIGNAL_OUTCOMES.get(exc.signal, ("cooldown", TECH_COOLDOWN_S))
        leased.release(outcome, note=str(exc)[:300], cooldown_s=cooldown, error_class=exc.signal)
        raise
    except errors.UpstreamError as exc:
        leased.release("cooldown", note=str(exc)[:300], cooldown_s=TECH_COOLDOWN_S,
                       error_class="technical")
        raise
    except errors.JobCancelled:
        leased.release("keep")
        raise
    except Exception as exc:  # 未预料的错误：只做短暂冷却，不让一个账号被永久占用
        leased.release("cooldown", note=str(exc)[:300], cooldown_s=TECH_COOLDOWN_S,
                       error_class="error")
        raise
    else:
        leased.release("ok")
