"""Read only explicit, local Batch 1 configuration. Never source a shell."""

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
STAGES = ("FAST_LLM", "REASONING_LLM")


@dataclass(frozen=True)
class Route:
    base_url: str
    model: str
    key: str = field(repr=False)
    input_price: Decimal
    output_price: Decimal
    ceiling: Decimal


@dataclass(frozen=True)
class Live:
    root: Path
    fast: Route
    deep: Route
    budget: Decimal

    def scrub(self, text):
        return "\n".join(
            "[已隐去]"
            if self.fast.key in line
            or self.deep.key in line
            or re.search(
                r"(?i)authorization|bearer|api.?key|cookie|password|密钥|私钥|密码|凭据|\bsk-",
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


def load_live(report):
    raw = os.getenv("LONEWOLF_DATA_DIR", "")
    try:
        if not raw or not Path(raw).is_absolute():
            raise ValueError
        root = safe_path(Path(raw))
        if root.resolve().is_relative_to(Path.cwd()) or not root.is_dir():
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

    for name, expected in dict(
        ZSXQ_ENABLED="false",
        ANNOUNCEMENT_FETCH_ENABLED="false",
        NOTIFIER_CHANNEL="none",
        LONEWOLF_OFFLINE="true",
        LONEWOLF_MOCK="true",
    ).items():
        default = expected if name.startswith("LONEWOLF_") else ""
        check(
            values.get(name, default).lower() == expected
            and os.getenv(name, expected).lower() == expected,
            f"星球、公告、通知须关闭，离线模拟保护须开启 {name}={expected}",
        )
    routes = []
    for stage in STAGES:
        url = values.get(stage + "_BASE_URL", "")
        model = values.get(stage + "_MODEL", "")
        check(url in PRICES, stage + " 标准端点白名单，禁止 Coding Plan")
        check(valid_route(url, model), stage + " 模型与端点配对")
        key = values.get(stage + "_API_KEY", "")
        if not key or key.startswith("your_"):
            key = ""
            if (
                stage == STAGES[1]
                and url == GLM
                and routes
                and routes[0].base_url == GLM
            ):
                key = routes[0].key
        check(bool(re.fullmatch(r"[a-zA-Z0-9._~-]+", key)), stage + " 密钥")
        try:
            inp, out = PRICES.get(url, ("", ""))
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
        except ValueError:
            check(False, stage + " 单价和预留须为有限正数")
    try:
        budget = positive(values.get("DAILY_LLM_BUDGET_CNY", "10.0"))
        check(True, f"每日预算 {budget} 元")
    except ValueError:
        check(False, "每日预算须为有限正数")
        return None
    return Live(root, *routes, budget) if valid else None
