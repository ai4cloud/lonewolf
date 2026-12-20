import * as fs from "node:fs";
import { join } from "node:path";
import { randomBytes } from "node:crypto";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { createServer } from "node:net";
import { get } from "node:http";
import { setTimeout as pause } from "node:timers/promises";
import {
  root,
  uvCache,
  npmCache,
  ownRoot,
  recordInterpreter,
  checkData,
  mark,
  requireSafe,
  Problem,
  stat,
  digest,
  assets,
} from "./try-paths.mjs";

const [mode, reset, browser, start] = process.argv.slice(2);
const project = join(import.meta.dirname, "..");
const frontend = join(project, "frontend");
const data = join(root, "data-" + mode);
const tmp = join(root, "tmp");
const venv = join(root, "venv");
const cli = join(venv, "bin/lonewolf");
const host = "127.0.0.1";
const offline = process.env.LONEWOLF_TRY_OFFLINE === "1" ? ["--offline"] : [];
const env = {
  PATH: process.env.PATH,
  HOME: root,
  TMPDIR: tmp,
  PYTHONDONTWRITEBYTECODE: "1",
  UV_PROJECT_ENVIRONMENT: venv,
  UV_CACHE_DIR: uvCache,
  UV_NO_CONFIG: "true",
  UV_LINK_MODE: "copy",
  UV_PYTHON_INSTALL_DIR: join(root, "python"),
  npm_config_cache: npmCache,
  npm_config_userconfig: "/dev/null",
  npm_config_globalconfig: "/dev/null/none",
  npm_config_audit: "false",
  npm_config_fund: "false",
  npm_config_update_notifier: "false",
  npm_config_offline: String(Boolean(offline.length)),
  LONEWOLF_OFFLINE: "true",
  LONEWOLF_MOCK: "true",
  ZSXQ_ENABLED: "false",
  ANNOUNCEMENT_FETCH_ENABLED: "false",
  NOTIFIER_CHANNEL: "none",
  LONEWOLF_DATA_DIR: data,
  LONEWOLF_DUCKDB_PYTHON: join(venv, "bin/python"),
};

// A separate process group also covers grandchildren of npm and DuckDB.
let child,
  stopping = false;
function stop() {
  stopping = true;
  if (child?.pid && child.exitCode === null && !child.signalCode) {
    const target = child;
    try {
      process.kill(-target.pid, "SIGTERM");
    } catch {
      return;
    }
    const timer = setTimeout(() => {
      if (target.exitCode === null && !target.signalCode)
        try {
          process.kill(-target.pid, "SIGKILL");
        } catch {}
    }, 5000);
    timer.unref();
    target.once("close", () => clearTimeout(timer));
  }
}
process.on("SIGINT", stop);
process.on("SIGTERM", stop);
process.on("exit", stop);
function launch(command, args, options = {}) {
  if (stopping) throw new Problem("已停止试用");
  child = spawn(command, args, {
    cwd: root,
    env,
    detached: true,
    stdio: "ignore",
    ...options,
  });
  return once(child, "close").catch(() => [-1]);
}
async function run(command, args, problem, options) {
  const [code] = await launch(command, args, options);
  if (code !== 0) throw new Problem(problem);
}

async function preparePython() {
  const stamp = join(venv, ".inputs");
  const key = project + "\n" + digest(["uv.lock", "pyproject.toml"], project);
  if (
    stat(cli)?.isFile() &&
    fs.existsSync(env.LONEWOLF_DUCKDB_PYTHON) &&
    stat(stamp)?.isFile() &&
    fs.readFileSync(stamp, "utf8") === key
  )
    return;
  console.log("正在准备 Python 依赖…");
  // Reuse an existing uv-managed 3.12 without exposing user configuration to the app.
  const search = { ...env, HOME: process.env.HOME };
  delete search.UV_PYTHON_INSTALL_DIR;
  const found = launch(
    "uv",
    ["python", "find", "--offline", "--system", "3.12"],
    { env: search, stdio: ["ignore", "pipe", "ignore"] }
  );
  let python = "";
  child.stdout.on("data", (chunk) => (python += chunk));
  if ((await found)[0] === 0) env.UV_PYTHON = python.trim();
  try {
    await run(
      "uv",
      ["sync", "--locked", ...offline, "--project", project],
      "Python 环境准备失败，请检查 uv、Python 3.12 和依赖缓存"
    );
  } finally {
    // Allow retry after a cache miss left a partial virtual environment.
    recordInterpreter();
  }
  fs.writeFileSync(stamp, key);
}

async function prepareUI(stage) {
  const ui = join(root, "ui");
  const dist = join(ui, "dist");
  const stamp = join(ui, ".inputs");
  requireSafe(
    stat(frontend)?.isDirectory() && stat(join(frontend, "src"))?.isDirectory()
  );
  const files = [
    "package.json",
    "package-lock.json",
    "index.html",
    "tsconfig.json",
    "verify.mjs",
    "vite.config.mjs",
    ...fs
      .readdirSync(join(frontend, "src"), { recursive: true })
      .sort()
      .filter((f) => /\.(js|ts|tsx|jsx|css|svg|json)$/.test(f))
      .map((f) => join("src", f)),
  ];
  const key = digest(files, frontend);
  let hash = assets(dist);
  if (
    !hash ||
    !stat(stamp)?.isFile() ||
    fs.readFileSync(stamp, "utf8") !== key + hash
  ) {
    console.log("正在构建本地页面…");
    const cwd = join(stage, "ui");
    for (const f of files) {
      const to = join(cwd, f);
      fs.mkdirSync(join(to, ".."), { recursive: true });
      fs.copyFileSync(join(frontend, f), to);
    }
    await run(
      "npm",
      ["ci", ...offline, "--ignore-scripts"],
      "页面依赖安装失败，请检查 npm 和依赖缓存",
      { cwd }
    );
    await run(
      "npm",
      ["run", "build"],
      "本地页面构建失败，请检查 Node.js 版本和前端源码",
      { cwd }
    );
    hash = assets(join(cwd, "dist"), true);
    requireSafe(hash);
    fs.mkdirSync(ui, { recursive: true });
    replace(join(cwd, "dist"), dist, join(stage, "old-dist"));
    fs.writeFileSync(stamp, key + hash);
  }
  return { dist, hash };
}

function replace(from, to, backup) {
  const prior = stat(to);
  if (prior) fs.renameSync(to, backup);
  try {
    fs.renameSync(from, to);
  } catch (e) {
    if (prior) fs.renameSync(backup, to);
    throw e;
  }
}

async function prepare() {
  fs.mkdirSync(tmp, { recursive: true });
  const stage = fs.mkdtempSync(join(tmp, "prepare-"));
  try {
    await preparePython();
    if (reset === "yes" && stat(join(data, "rules"))) {
      // Accept only rule files registered by the approval history.
      await run(
        env.LONEWOLF_DUCKDB_PYTHON,
        [
          "-IB",
          "-c",
          [
            "from backend.evolution.history import root, files",
            "base=root()",
            "actual={str(p.relative_to(base)) for p in (base/'rules').rglob('*') if p.is_file()}",
            "if actual != set(files(base)): raise ValueError()",
          ].join("\n"),
        ],
        "发现未登记的规则文件，拒绝重置"
      );
    }
    const { dist, hash } = await prepareUI(stage);
    const web = join(data, "web");
    if (!stat(data) || reset === "yes") {
      console.log("正在生成合成样本…");
      const next = join(stage, "data");
      await run(
        cli,
        [mode === "m3" ? "m3-demo" : "m1b-demo"],
        "演示初始化失败，请检查本机依赖和可用空间",
        { env: { ...env, LONEWOLF_DATA_DIR: next } }
      );
      mark(next, mode);
      fs.cpSync(dist, join(next, "web"), { recursive: true });
      checkData(data, mode);
      replace(next, data, join(stage, "old-data"));
    } else if (assets(web) !== hash) {
      const next = join(stage, "web");
      fs.cpSync(dist, next, { recursive: true });
      replace(next, web, join(stage, "old-web"));
    }
  } finally {
    fs.rmSync(stage, { recursive: true, force: true });
  }
}

async function findPort() {
  for (let p = Number(start); p <= 65535 && !stopping; p++) {
    const server = createServer();
    try {
      server.listen(p, host);
      await once(server, "listening");
      server.close();
      return p;
    } catch (e) {
      if (e.code !== "EADDRINUSE")
        throw new Problem("无法监听本机端口，请检查权限或改用 --port");
    }
  }
  throw new Problem("端口已占满，请改用 --port 指定其他起始端口");
}

function probe(port, nonce) {
  return new Promise((resolve) => {
    const req = get(
      { host, port, path: "/", agent: false, signal: AbortSignal.timeout(750) },
      (res) => {
        res.resume();
        res.on("end", () =>
          resolve(
            res.statusCode === 200 && res.headers["x-lonewolf-try"] === nonce
          )
        );
        res.on("error", () => resolve(false));
      }
    );
    req.on("error", () => resolve(false));
  });
}
async function serve(port) {
  const nonce = randomBytes(16).toString("hex");
  const closed = launch(cli, ["web", "--host", host, "--port", String(port)], {
    env: { ...env, LONEWOLF_TRY_NONCE: nonce },
  });
  const deadline = Date.now() + 30000;
  try {
    while (!stopping) {
      const ready = await probe(port, nonce);
      if (!child.pid || child.exitCode !== null || child.signalCode) break;
      if (ready && !stopping) {
        const url = "http://" + host + ":" + port + "/";
        console.log(
          "工作台已就绪 · " +
            (mode === "m3" ? "M3 满样本" : "M1b 演示") +
            " · 离线模拟\n" +
            url
        );
        console.log(
          "按 Ctrl+C 停止。用 --m3 查看进化诊断，--reset 重建当前模式。"
        );
        if (browser === "yes") {
          const opener = spawn(
            process.platform === "darwin" ? "open" : "xdg-open",
            [url],
            { stdio: "ignore", detached: true }
          );
          opener.on("error", () => {});
          opener.on("close", (code) => {
            if (code !== 0) console.error("请手动打开上方地址");
          });
          opener.unref();
        }
        await closed;
        break;
      }
      if (Date.now() > deadline)
        throw new Problem("首页响应超时，请检查本地环境或改用 --port");
      await pause(120);
    }
    if (!stopping)
      throw new Problem("服务提前退出，请检查数据目录和端口，或改用 --port");
  } finally {
    stop();
    await closed;
  }
}

try {
  requireSafe(
    ["demo", "m3"].includes(mode) &&
      /^\d{1,5}$/.test(start) &&
      Number(start) > 0 &&
      Number(start) <= 65535
  );
  ownRoot();
  checkData(data, mode);
  const port = await findPort();
  await prepare();
  await serve(port);
} catch (e) {
  console.error(
    "错误：" +
      (e instanceof Problem
        ? e.message
        : "请检查试用目录、权限和本地依赖，必要时换用全新目录")
  );
  process.exitCode = 1;
}
