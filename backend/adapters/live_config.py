"""Read only explicit, local live configuration. Never source a shell."""

import logging
import os
import re
import stat
from contextlib import ExitStack
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from backend.store import safe_path

GLM = "https://open.bigmodel.cn/api/paas/v4"
DS = "https://api.deepseek.com"
# Local planning assumptions in CNY per million input/output tokens.
PRICES = {GLM: ("50", "150"), DS: ("30", "120")}
DS_LEGACY_PRICES = {"deepseek-chat": ("4", "8"), "deepseek-reasoner": ("4", "16")}
# Retired provider names remain available as local configuration aliases.
DS_LEGACY_THINKING = {"deepseek-chat": "disabled", "deepseek-reasoner": "enabled"}
STAGES = ("FAST_LLM", "REASONING_LLM")


@dataclass(frozen=True)
class Route:
    base_url: str
    model: str
    key: str = field(repr=False)
    input_price: Decimal
    output_price: Decimal
    ceiling: Decimal

    @property
    def thinking(self):
        return DS_LEGACY_THINKING.get(self.model) if self.base_url == DS else None

    @property
    def request_model(self):
        return "deepseek-flash" if self.thinking else self.model


@dataclass(frozen=True)
class Live:
    root: Path
    fast: Route | None
    deep: Route | None
    budget: Decimal
    market_key: str = field(default="", repr=False)
    backup_key: str = field(default="", repr=False)
    announcements: bool = False
    download_host: str = ""
    secrets: tuple[str, ...] = field(default=(), repr=False)
    opencli: Path | None = field(default=None, repr=False)
    groups: tuple[str, ...] = field(default=(), repr=False)
    pages: int = 15
    vision_hashes: tuple[str, ...] = field(default=(), repr=False)

    def scrub(self, text):
        keys = (
            *self.secrets,
            self.market_key,
            self.backup_key,
            *(r.key for r in (self.fast, self.deep) if r),
        )
        return "\n".join(
            "[已隐去]"
            if any(k and k in line for k in keys)
            or re.search(
                r"(?i)https?://|signature=|token=|authorization|bearer|api.?key|cookie|password|密钥|私钥|密码|凭据|\bsk-",
                line,
            )
            else line
            for line in text.split("\n")
        )


def valid_route(url, model):
    prefix = {GLM: "glm", DS: "deepseek"}.get(url)
    return prefix is not None and bool(re.fullmatch(prefix + r"-[a-z0-9.-]+", model))


def read_env(root):
    path = safe_path(root / ".env")
    # Pin each component; never reopen the validated name for reading.
    with ExitStack() as stack:
        parent = None
        for index, part in enumerate(path.parts):
            before = os.stat(part, dir_fd=parent, follow_symlinks=False)
            leaf = index == len(path.parts) - 1
            if leaf and (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1):
                raise ValueError
            fd = os.open(
                part,
                os.O_RDONLY
                | os.O_NOFOLLOW
                | os.O_NONBLOCK
                | (0 if leaf else os.O_DIRECTORY),
                dir_fd=parent,
            )
            stack.callback(os.close, fd)
            if not os.path.samestat(before, os.fstat(fd)):
                raise ValueError
            parent = fd
        if not leaf or before.st_size > 65536:
            raise ValueError
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(65537)
        after = os.fstat(fd)
        if (
            after.st_nlink != 1
            or before.st_ctime_ns != after.st_ctime_ns
            or len(raw) != before.st_size
            or not os.path.samestat(after, safe_path(path).lstat())
        ):
            raise ValueError
    return raw.decode("utf-8-sig"), bool(after.st_mode & 0o077)


def parse(raw):
    values = {}
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, value = line.partition("=")
        if (
            not sep
            or not re.fullmatch("[A-Z][A-Z0-9_]*", name)
            or name in values
            or value != value.strip()
            or any(c.isspace() for c in value)
        ):
            raise ValueError
        values[name] = value
    return values


def positive(value):
    # Bound scale and magnitude so token billing stays exact and storable.
    if not re.fullmatch(r"(?:[0-9]{1,9}(?:\.[0-9]{1,9})?|\.[0-9]{1,9})", value):
        raise ValueError
    number = Decimal(value)
    if not number.is_finite() or number <= 0:
        raise ValueError
    return number


def load_live(
    report,
    *,
    market=False,
    llm=True,
    static=False,
    zsxq=False,
    setup=False,
    max_pages=None,
):
    raw = os.getenv("LONEWOLF_DATA_DIR", "")
    try:
        if not raw or not Path(raw).is_absolute():
            raise ValueError
        root = safe_path(Path(raw))
        if zsxq or setup:
            from backend.adapters.zsxq_setup import local as local_path

            local_path(root)
            for name in ("inbox", "reports", "cache", "memory/supply_chains"):
                directory = safe_path(root / name)
                if directory.exists() and not directory.is_dir():
                    raise ValueError
            for suffix in ("", "-journal", "-wal", "-shm"):
                db = safe_path(root / ("workbench.sqlite" + suffix))
                if db.is_dir():
                    raise ValueError
        cwd = Path.cwd()
        home = Path.home().resolve()
        local = cwd == home and home / ".local/share" in root.resolve().parents
        if not root.is_dir() or (root.resolve().is_relative_to(cwd) and not local):
            raise ValueError
    except (OSError, ValueError):
        report(
            "失败 需要显式 LONEWOLF_DATA_DIR，使用仓库、工作目录及同步区外的独立绝对目录"
        )
        return None
    report("通过 数据目录")
    try:
        text, wide = read_env(root)
        values = parse(text)
    except (OSError, ValueError):
        report("失败 数据目录下 .env 缺失、路径不安全或格式错误")
        return None
    report("通过 .env 文件与格式")
    if wide:
        warning = ".env 权限过宽，建议 chmod 600"
        logging.getLogger(__name__).warning(warning)
        report("警告 " + warning)
    else:
        report("通过 .env 权限")
    valid = True

    def check(ok, label):
        nonlocal valid
        report(("通过 " if ok else "失败 ") + label)
        valid &= bool(ok)

    primary = values.get("HITHINK_FINANCE_API_KEY", "")
    backup = values.get("HITHINK_FINANCE_BACKUP_API_KEY", "")
    if static and primary and not primary.startswith("your_"):
        market = True
        llm = any(
            values.get(stage + "_API_KEY")
            and not values[stage + "_API_KEY"].startswith("your_")
            for stage in STAGES
        )
    for name, expected in dict(
        ZSXQ_ENABLED="true" if zsxq else "false",
        NOTIFIER_CHANNEL="none",
        LONEWOLF_OFFLINE="true",
        LONEWOLF_MOCK="true",
    ).items():
        default = "false" if name == "ZSXQ_ENABLED" else expected
        check(
            values.get(name, default).lower() == expected
            and os.getenv(name, expected).lower() == expected,
            f"接入授权、通知关闭与离线保护 {name}={expected}",
        )
    binary, groups, pages = None, (), 15
    vision = values.get("ZSXQ_VISION_ENABLED", "false").lower()
    vision_hashes = ()
    if vision != "false":
        vision_hashes = tuple(values.get("ZSXQ_VISION_SHA256", "").split(","))
        check(
            vision == "true"
            and zsxq
            and llm
            and values.get("FAST_LLM_BASE_URL") == DS
            and values.get("FAST_LLM_MODEL") == "deepseek-flash"
            and all(re.fullmatch("[0-9a-f]{64}", item) for item in vision_hashes),
            "视觉需星球与标准模型联合授权、deepseek-flash 和逐图 SHA256 白名单",
        )
    if zsxq or setup:
        from backend.adapters.zsxq_setup import executable

        try:
            binary = executable(values.get("OPENCLI_BIN", "opencli"))
        except (ValueError, OSError):
            check(False, "OPENCLI_BIN 须为 opencli 或安全的可执行绝对路径")
        limit = values.get("ZSXQ_MAX_PAGES_PER_RUN", "15")
        if not re.fullmatch(r"[1-9]|1[0-5]", limit):
            check(False, "星球页数须为 1 到 15")
        else:
            pages = int(limit)
        if max_pages is not None:
            check(
                type(max_pages) is int and 1 <= max_pages <= pages,
                "命令行页数只能收紧配置",
            )
            pages = max_pages
    if zsxq:
        ids = values.get("ZSXQ_GROUP_IDS") or values.get("ZSXQ_GROUP_ID", "")
        groups = tuple(dict.fromkeys(ids.split(",")))
        check(
            all(re.fullmatch("[0-9]+", g) for g in groups),
            "星球编号须为英文逗号分隔的纯数字",
        )
    flag = "ANNOUNCEMENT_FETCH_ENABLED"
    announcements = values.get(flag, "false" if zsxq or setup else "").lower()
    allowed = {"true", "false"} if market else {"false"}
    check(
        announcements in allowed and os.getenv(flag, "false").lower() in allowed,
        "公告开关仅行情模式允许开启"
        + ("（已开启）" if market and announcements == "true" else ""),
    )
    host = values.get("HITHINK_FINANCE_DOWNLOAD_HOST", "").lower()
    if market:

        def valid_key(key):
            return bool(re.fullmatch(r"[a-zA-Z0-9._~-]+", key)) and not key.startswith(
                "your_"
            )

        check(valid_key(primary), "同花顺行情主密钥")
        check(
            not backup or (backup != primary and valid_key(backup)),
            "同花顺备灾密钥可选且须与主密钥不同",
        )
        check(
            not host
            or (
                len(host) <= 253
                and re.fullmatch(
                    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host
                )
                and not host.endswith((".local", ".internal", ".localhost"))
            ),
            "独立 HTTPS 下载主机",
        )
    options = dict(
        market_key=primary if market else "",
        backup_key=backup if market else "",
        announcements=market and announcements == "true",
        download_host=host,
        secrets=tuple(
            v for k, v in values.items() if k.endswith(("_API_KEY", "_TOKEN")) and v
        ),
        opencli=binary,
        groups=groups,
        pages=pages,
        vision_hashes=vision_hashes,
    )
    if not llm:
        return (
            Live(root, None, None, Decimal(0), **options)
            if valid and (market or zsxq or setup)
            else None
        )
    pairs = [
        (values.get(stage + "_BASE_URL", ""), values.get(stage + "_MODEL", ""))
        for stage in STAGES
    ]
    for stage, (url, model) in zip(STAGES, pairs, strict=True):
        check(url in PRICES, stage + " 标准端点白名单，禁止 Coding Plan")
        check(valid_route(url, model), stage + " 模型与端点配对")
    shared_endpoint = pairs[0][0] == pairs[1][0] and all(
        valid_route(url, model) for url, model in pairs
    )
    routes = []
    for stage, (url, model) in zip(STAGES, pairs, strict=True):
        key = values.get(stage + "_API_KEY", "")
        if not key and stage == STAGES[1] and shared_endpoint:
            key = values.get(STAGES[0] + "_API_KEY", "")
        check(
            bool(re.fullmatch(r"[a-zA-Z0-9._~-]+", key))
            and not key.startswith("your_"),
            stage + " 密钥",
        )
        try:
            inp, out = PRICES.get(url, ("", ""))
            if url == DS:
                inp, out = DS_LEGACY_PRICES.get(model, (inp, out))
            route = Route(
                url,
                model,
                key,
                positive(values.get(stage + "_INPUT_CNY_PER_MILLION", inp)),
                positive(values.get(stage + "_OUTPUT_CNY_PER_MILLION", out)),
                positive(values.get(stage + "_CEILING_CNY", "0.5")),
            )
            routes.append(route)
            check(
                True,
                f"{stage} 输入/输出单价 {route.input_price}/{route.output_price} 元/百万 token，预留 {route.ceiling} 元",
            )
            if route.thinking:
                report(
                    f"{stage} {route.model} 请求模型 {route.request_model}，thinking={route.thinking}"
                )
        except ValueError:
            check(False, stage + " 单价和预留须为有限正数")
    try:
        budget = positive(values.get("DAILY_LLM_BUDGET_CNY", "10.0"))
        check(True, f"每日预算 {budget} 元")
    except ValueError:
        check(False, "每日预算须为有限正数")
        return None
    return Live(root, *routes, budget, **options) if valid else None
