"""Local OpenCLI preflight. Only setup may eject or create an extension."""

import os
import re
import shutil
import stat
import subprocess
from contextlib import ExitStack, contextmanager
from pathlib import Path

from backend.store import safe_path

SOURCE = Path(__file__).with_name("opencli_zsxq")
FILES = ("sync.js", "file-url.js")


class SetupError(ValueError):
    pass


def local(path):
    if any(
        s in part.casefold()
        for part in path.parts
        for s in (
            "dropbox",
            "onedrive",
            "icloud",
            "cloudstorage",
            "google drive",
            "mobile documents",
        )
    ):
        raise ValueError
    return safe_path(path)


def executable(value):
    if value == "opencli":
        value = shutil.which(value) or ""
    path = local(Path(value))
    if (
        not path.is_file()
        or not os.access(path, os.X_OK)
        or path.stat().st_mode & 0o022
    ):
        raise ValueError
    return path


def command(binary, *args):
    # Do not pass API keys, proxy variables, NODE_OPTIONS or a shell to OpenCLI.
    env = {
        k: os.environ[k] for k in ("HOME", "PATH", "LANG", "TMPDIR") if k in os.environ
    }
    timed_out = False
    try:
        result = subprocess.run(
            [str(executable(str(binary))), *args],
            shell=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=30,
            check=False,
            env=env,
            cwd=Path.home(),
        )
        if result.returncode == 0 and len(result.stdout) <= 8_000_000:
            return result.stdout.decode("utf-8").strip()
    except subprocess.TimeoutExpired:
        timed_out = True
    except (OSError, ValueError):
        pass
    if timed_out:
        raise TimeoutError("OpenCLI 超时")
    raise RuntimeError("OpenCLI 执行失败")


def installed(name):
    # The repository also supports injecting a registry in offline Node tests.
    # Bind the host SDK only in the ejected module.
    if SOURCE.is_symlink() or (SOURCE / name).is_symlink():
        raise SetupError("仓库内扩展不能是符号链接")
    source = (SOURCE / name).read_bytes()
    return (
        source
        + b'\nimport { cli, Strategy } from "@jackwener/opencli/registry";\nregister(cli, undefined, Strategy.COOKIE);\n'
    )


@contextmanager
def directory(path):
    # Pin all parents. Refuse both symlink substitution and path traversal.
    with ExitStack() as stack:
        fd = None
        for part in local(path).parts:
            fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            stack.callback(os.close, fd)
        yield fd


def inspect(path, install):
    local(path)
    if (
        not os.getenv("HOME")
        or not Path.home().is_dir()
        or any(p.exists() and not p.is_dir() for p in path.parents)
    ):
        raise SetupError("扩展目录不安全")
    if not path.exists():
        if install:
            return False
        raise SetupError("未找到扩展，请先运行 setup-zsxq")
    with directory(path) as fd:
        for name in FILES:
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                if install:
                    continue
                raise SetupError("缺少扩展，请先运行 setup-zsxq") from None
            expected = installed(name)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size != len(expected)
            ):
                raise SetupError("扩展路径不安全或已有定制，已保留原文件，请手动核对")
            with os.fdopen(
                os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd),
                "rb",
            ) as stream:
                if (
                    not os.path.samestat(info, os.fstat(stream.fileno()))
                    or stream.read(len(expected) + 1) != expected
                ):
                    raise SetupError("扩展内容不同，已保留原文件，请手动核对")
    return True


def prepare(binary, *, install=False):
    path = Path.home() / ".opencli/clis/zsxq"
    try:
        present = inspect(path, install)
        version = command(binary, "--version")
        match = re.fullmatch(
            r"(?i)(?:opencli\s+)?v?(\d+)\.\d+\.\d+(?:[-+][\w.-]+)?", version
        )
        if not match or int(match[1]) < 1:
            raise SetupError("无法确认 OpenCLI 版本，请核对安装")
        if install:
            if not present:
                command(binary, "adapter", "eject", "zsxq")
                if not inspect(path, True):
                    raise SetupError(
                        "未生成扩展目录，请手动执行 opencli adapter eject zsxq"
                    )
            with directory(path) as fd:
                for name in FILES:
                    try:
                        target = os.open(
                            name,
                            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                            0o600,
                            dir_fd=fd,
                        )
                    except FileExistsError:
                        continue
                    with os.fdopen(target, "wb") as stream:
                        stream.write(installed(name))
            inspect(path, False)
            print(
                "扩展就绪。回滚时只移走本次新增的 ~/.opencli/clis/zsxq/ 下 sync.js 和 file-url.js，保留其他文件。"
            )
        print("通过 OpenCLI 版本与扩展完整性检查")
    except SetupError:
        raise
    except (OSError, RuntimeError, ValueError):
        raise SetupError(
            "请核对 OpenCLI 路径、版本和 adapter eject zsxq 状态"
        ) from None
