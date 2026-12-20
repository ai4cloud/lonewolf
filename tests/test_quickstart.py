"""Quickstart acceptance. Opt in to real loopback with warmed, isolated caches."""

import errno
import json
import os
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

import pytest

from backend.store import PROJECT

TRY = "./scripts/try.sh"
HOST = "127.0.0.1"


def environment(root):
    return os.environ | dict(
        LONEWOLF_TRY_HOME=str(root),
        LONEWOLF_TRY_OFFLINE="1",
        LONEWOLF_OFFLINE="false",
        LONEWOLF_MOCK="false",
        ZSXQ_ENABLED="true",
        ANNOUNCEMENT_FETCH_ENABLED="true",
        NOTIFIER_CHANNEL="telegram",
        UV_PROJECT_ENVIRONMENT=str(Path(root).parent / "unexpected"),
        NODE_OPTIONS="--invalid-option",
        PYTHONPATH="/invalid",
    )


def invoke(*args, env):
    return subprocess.run(
        args, cwd=PROJECT, env=env, capture_output=True, text=True, timeout=30
    )


def reject(env, *args, error="错误"):
    result = invoke(TRY, *args, env=env)
    assert result.returncode and error in result.stderr, result
    assert not re.search("Traceback|Error:|node:|at file:", result.stderr)


def test_qs01_preflight(tmp_path):
    tools = tmp_path / "bin"
    tools.mkdir()
    root = tmp_path / "try"
    env = environment(root) | dict(PATH=str(tools))
    for help_option in ["--help", "-h"]:
        out = invoke(TRY, help_option, env=env)
        assert out.returncode == 0 and "用法" in out.stdout
    reject(env, "--bad", error="未知")
    reject(env, "--port", error="端口")
    for port in ("-1", "0", "65536", "abc", "1e2", "--reset", "9999999999999999999"):
        reject(env, "--port", port, error="端口")
    reject(env, error="uv")
    (tools / "uv").symlink_to(shutil.which("uv"))
    reject(env, error="Node.js")
    fake = tools / "node"
    for code in ["exit 1", "echo v22.12.0"]:
        fake.write_text("#!/bin/sh\n" + code + "\n")
        fake.chmod(0o700)
        reject(env, error="Node.js")
    fake.unlink()
    fake.symlink_to(shutil.which("node"))
    reject(env, error="npm")
    assert not root.exists()


@pytest.fixture
def trial(tmp_path):
    if os.getenv("LONEWOLF_TRY_OFFLINE") != "1":
        pytest.skip("仅在备好隔离缓存并允许回环的离线验收中启动")
    return tmp_path.resolve() / "try home"


# Separate interpreter, numeric loopback only. Keep conftest's socket ban intact.
def http(port, path, body=None):
    response = subprocess.check_output(
        [
            sys.executable,
            "-IB",
            "-c",
            """
import http.client,sys
c=http.client.HTTPConnection("127.0.0.1",int(sys.argv[1]),timeout=5)
body=sys.argv[3] or None
c.request("POST" if body else "GET",sys.argv[2],body,{"Content-Type":"application/json"})
r=c.getresponse()
assert r.status==200,r.status
sys.stdout.buffer.write(r.read())
""",
            str(port),
            path,
            json.dumps(body) if body else "",
        ]
    )
    return json.loads(response) if path != "/" else response


def status():
    return subprocess.check_output(["git", "status", "--short"], cwd=PROJECT)


def listener(root, port):
    parent = (root / ".running").read_text()
    pid = int(subprocess.check_output(["pgrep", "-P", parent]))
    if sys.platform == "linux":
        inodes = {os.readlink(f) for f in Path(f"/proc/{pid}/fd").iterdir()}
        endpoints = [
            cols[1]
            for name in ("tcp", "tcp6")
            for line in Path("/proc/net", name).read_text().splitlines()[1:]
            if (cols := line.split())[3] == "0A" and f"socket:[{cols[9]}]" in inodes
        ]
        assert endpoints == [f"0100007F:{port:04X}"]
    else:
        lines = subprocess.check_output(
            ["lsof", "-nP", "-a", "-p", str(pid), "-iTCP", "-sTCP:LISTEN", "-Fn"],
            text=True,
        )
        assert [s for s in lines.splitlines() if s.startswith("n")] == [
            f"n{HOST}:{port}"
        ]
    return pid


@contextmanager
def occupied(port):
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((HOST, port))
        sock.listen()
        yield sock


@contextmanager
def serving(root, *args, stop=signal.SIGTERM):
    before = status()
    proc = subprocess.Popen(
        [TRY, "--no-open", *args],
        cwd=PROJECT,
        env=environment(root),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    output = b""
    try:
        deadline = time.monotonic() + 120
        while b"Ctrl+C" not in output:
            ready, _, _ = select.select(
                [proc.stdout], [], [], max(0, deadline - time.monotonic())
            )
            assert ready, output.decode()
            chunk = os.read(proc.stdout.fileno(), 4096)
            assert chunk, output.decode()
            output += chunk
        text = output.decode()
        assert "localhost" not in text and "0.0.0.0" not in text
        assert "离线模拟" in text and ("M3" if "--m3" in args else "M1b") in text
        port = int(re.search(r"http://127\.0\.0\.1:(\d+)/", text)[1])
        pid = listener(root, port)
        assert status() == before
        assert b"/assets/" in http(port, "/")
        yield port, text
    finally:
        proc.send_signal(stop)
        proc.wait(timeout=15)
        proc.stdout.close()
    assert proc.returncode == 128 + stop
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    with occupied(port):
        assert status() == before
    assert not (root.parent / "unexpected").exists()
    print(f"端口 {port}，{stop.name} 后进程退出并可重绑，Git 前中后均为 {before!r}")


def test_qs02_fresh_and_signals(trial):
    for sig in (signal.SIGTERM, signal.SIGINT):
        with serving(trial, stop=sig) as (port, _):
            assert http(port, "/api/runs")[0]["run_date"] == "2026-12-18"


def stamps(*files):
    return [(p.stat().st_ino, p.stat().st_mtime_ns) for p in files]


def test_qs03_feedback_cache_reset(trial):
    data = trial / "data-demo"
    dist = trial / "ui/dist/index.html"
    web = data / "web/index.html"
    cli = trial / "venv/bin/lonewolf"
    with serving(trial) as (port, _):
        run = http(port, "/api/runs")[0]["run_id"]
        http(port, "/api/feedback", dict(run_id=run, seconds=79, action="useful"))
    original = stamps(cli, dist, web)
    with serving(trial) as (port, text):
        assert http(port, "/api/stats")["2026-12-18"]["seconds"] == 79
        assert "构建" not in text and stamps(cli, dist, web) == original
    with serving(trial, "--m3"):
        pass
    other = trial / "data-m3/workbench.sqlite"
    preserved = stamps(cli, dist, other)
    with serving(trial, "--reset") as (port, _):
        assert http(port, "/api/stats")["2026-12-18"]["seconds"] == 0
        assert http(port, "/api/runs")[0]["run_id"] != run
        assert stamps(cli, dist, other) == preserved
    print("反馈 79 → 79 → 0，venv、dist 和另一模式库的 inode 及纳秒修改时间未变")
    web.unlink()
    with serving(trial) as (_, text):
        assert web.is_file() and "构建" not in text
    next((dist.parent / "assets").glob("*.js")).unlink()
    with serving(trial) as (_, text):
        assert "构建" in text and stamps(dist)[0] != original[1]
    extra = data / "inbox/personal.txt"
    extra.write_text("保留")
    reject(environment(trial), "--reset")
    assert extra.read_text() == "保留"
    extra.unlink()
    outside = trial.parent / "outside"
    outside.mkdir()
    alias = data / "web/assets/shortcut"
    alias.symlink_to(outside)
    reject(environment(trial), "--reset", error="物理目录")
    assert not list(outside.iterdir())
    alias.unlink()
    # An initialization failure must leave the previous data published.
    old = stamps(data / "workbench.sqlite")
    cli.chmod(0o600)
    reject(environment(trial), "--reset", error="初始化失败")
    assert stamps(data / "workbench.sqlite") == old
    cli.chmod(0o700)
    (data / ".demo").unlink()
    reject(environment(trial), "--reset")
    assert (data / "workbench.sqlite").exists()


def test_qs04_cli_guards(tmp_path):
    env = os.environ.copy()
    del env["LONEWOLF_DATA_DIR"]
    for directory, error in [(None, "显式"), (tmp_path, "空目录")]:
        if directory:
            env["LONEWOLF_DATA_DIR"] = str(directory)
        result = invoke("lonewolf", "m3-demo", env=env)
        assert result.returncode and error in result.stderr
    env.update(LONEWOLF_DATA_DIR=str(tmp_path / "new"), LONEWOLF_MOCK="false")
    assert "离线模拟" in invoke("lonewolf", "m3-demo", env=env).stderr
    assert not (tmp_path / "new").exists()


def test_qs04_m3(trial):
    with serving(trial, "--m3") as (port, _):
        path = "/api/evolution"
        board = http(port, path)
        assert (
            board["l3"]["available"] >= 30
            and not board["history"]
            and not board["pending"]
        )
        assert not (trial / "data-demo").exists()
        assert len(http(port, "/api/stats")) == 30
        for layer in ("L1", "L2", "L3"):
            request = {"layer": layer}
            if layer == "L1":
                request["source"] = "模拟证券::合成团队"
            card = http(port, path + "/generate", request)
            assert card["proposal_id"]
        assert not http(port, path)["history"]
        http(port, path + "/approve", {"proposal_id": card["proposal_id"]})
        approved = http(port, path)["version"]
        http(
            port, path + "/rollback", dict(version=board["version"], baseline=approved)
        )
        assert http(port, path)["history"][-1]["action"] == "ROLLBACK"
    with serving(trial, "--m3", "--reset") as (port, _):
        assert not http(port, path)["history"]


def test_qs05_ports(trial):
    def assert_occupied(port):
        with pytest.raises(OSError) as conflict, occupied(port):
            pytest.fail("应有的端口冲突未发生")
        assert conflict.value.errno == errno.EADDRINUSE

    def check_shift(start, selected):
        assert selected > start
        for skipped in range(start, selected):
            assert_occupied(skipped)
        print(f"回环冲突 {start} → {selected}")

    with ExitStack() as sockets:
        try:
            sockets.enter_context(occupied(8765))
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
        with serving(trial, "--m3") as (port, _):
            check_shift(8765, port)
        # Never contact another listener. Independently prove that a listener
        # owned by this test survives both startup and shutdown.
        first = sockets.enter_context(occupied(0))
        while first.getsockname()[1] == 65535:
            first = sockets.enter_context(occupied(0))
        start = first.getsockname()[1]
        with serving(trial, "--port", str(start), "--m3") as (port, _):
            check_shift(start, port)
        assert first.getsockname() == (HOST, start)
        assert_occupied(start)
    with serving(trial, "--port", "18765", "--m3") as (port, _):
        assert port == 18765
    with occupied(65535):
        reject(environment(trial), "--port", "65535", error="占满")
    (trial / "venv/bin/lonewolf").chmod(0o600)
    reject(environment(trial), "--m3", "--no-open", error="提前退出")


def test_qs06_paths(tmp_path):
    parent = tmp_path.resolve()
    dest = parent / "outside"
    dest.mkdir()
    link = parent / "alias"
    link.symlink_to(dest)
    for name in ("repo", "worktree"):
        marker = parent / name / ".git"
        marker.parent.mkdir()
        marker.mkdir() if name == "repo" else marker.touch()
    for path in [
        PROJECT / "reject-try",
        parent / "SyNoLoGyDrIvE" / "try",
        link / "try",
        parent / "repo" / "try",
        parent / "worktree" / "try",
        parent / "bad" / ".." / "try",
        "relative",
        "/",
        "",
        parent / "broken",
    ]:
        if path == parent / "broken":
            path.symlink_to(parent / "missing")
        reject(environment(path), "--reset", error="物理目录")
    for name in ("venv", "ui", "data-demo", "data-m3", "tmp"):
        root = parent / name
        root.mkdir()
        (root / name).symlink_to(dest)
        reject(environment(root), "--reset", error="物理目录")
        assert list(root.iterdir()) == [root / name]
    assert not list(dest.iterdir()) and not (PROJECT / "reject-try").exists()
    assert not (parent / "bad").exists() and not (parent / "try").exists()


def test_qs07_readme():
    readme = (PROJECT / "README.md").read_text()
    for flag in ("", " --m3", " --reset", " --no-open", " --port 9000"):
        assert TRY + flag in readme
    for version in ("1A", "1B", "2", "3"):
        link = f"docs/M{version}_OFFLINE.md"
        assert link in readme and (PROJECT / link).is_file()
    assert os.access(PROJECT / TRY, os.X_OK)
