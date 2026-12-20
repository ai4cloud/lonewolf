"""No network clients or credentials. Ports are supplied by the offline host."""

import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Settings(BaseModel):
    model_config = ConfigDict(
        frozen=True, extra="forbid", allow_inf_nan=False, hide_input_in_errors=True
    )
    offline: Literal[True] = True
    mock: Literal[True] = True
    zsxq: bool = False
    announcements: bool = False
    group: str = "offline"
    max_pages: int = Field(15, ge=1, le=15)
    budget: float = Field(10, ge=0)
    channel: str = "none"
    target: str = Field("", repr=False)

    @classmethod
    def environment(cls):
        # Explicit allowlist. Never source dotenv, tokens or proxy settings.
        keys = dict(
            zsxq="ZSXQ_ENABLED",
            announcements="ANNOUNCEMENT_FETCH_ENABLED",
            offline="LONEWOLF_OFFLINE",
            mock="LONEWOLF_MOCK",
            group="ZSXQ_GROUP_ID",
            max_pages="ZSXQ_MAX_PAGES_PER_RUN",
            budget="DAILY_LLM_BUDGET_CNY",
            channel="NOTIFIER_CHANNEL",
            target="NOTIFIER_TARGET_USER_ID",
        )
        values = {k: os.environ[v] for k, v in keys.items() if v in os.environ}
        for k in ("offline", "mock"):
            if k in values:
                values[k] = values[k].lower() in ("true", "1")
        return cls(**values)

    def private(self):
        patterns = {
            "telegram": r"[1-9][0-9]*",
            "feishu_dm": r"ou_[a-zA-Z0-9]+",
            "wecom_dm": r"[A-Za-z][\w.-]*",
        }
        return (
            self.channel in patterns
            and bool(re.fullmatch(patterns[self.channel], self.target))
            and not self.target.lower().startswith(("group", "webhook", "chat"))
        )


def missing(*args):
    raise RuntimeError("未注入模拟接口")


@dataclass
class Ports:
    market: Callable = missing
    backup: Callable = missing
    risk_page: Callable = missing
    page: Callable = missing
    sleep: Callable = lambda seconds: None
    http_get: Callable = missing
    browser_note: Callable = missing
    image: Callable = missing
    ocr: Callable = missing
    vision: Callable = missing
    file_url: Callable = missing
    download: Callable = missing
    announcements: Callable = missing
    notify: Callable = missing
    fast: object = None
    deep: object = None


def redact(text):
    # Drop entire suspect lines rather than attempt to isolate the secret value.
    private = r"(?i)https?://|www\.|[?&](sig|token)|\bsk-|bearer|secret|token|password|auth|cookie|api.?key|credential|账号|密钥|私钥|密码|凭据|联系人|电话|微信|邮箱|@|1[3-9]\d{9}|(?:我(?:的)?|本人|个人)(?:持仓|买入|持有|持股)|持仓(?:数量|成本|股数|市值|\s*[:：\d])|成本价|持股数|建仓|仓位百分比|仓位\s*[:：为]?\s*[\d.]+\s*[%％成]|[\d.]+\s*[%％成]\s*仓位|my\s+(?:position|shares?|cost)|cost basis|contact"
    return "\n".join(
        "[已隐去]" if re.search(private, line) else line for line in text.splitlines()
    )
