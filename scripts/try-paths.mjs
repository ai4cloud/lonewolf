// For a trusted single-user directory. Never adopt an existing data collection.
import * as fs from "node:fs";
import { join, relative, dirname, basename, isAbsolute } from "node:path";
import { createHash } from "node:crypto";

export const root = (process.env.LONEWOLF_TRY_HOME || "").replace(/\/+$/, "");
const offline = process.env.LONEWOLF_TRY_OFFLINE === "1";
export const uvCache =
  (offline && process.env.UV_CACHE_DIR) || join(root, "uv");
export const npmCache =
  (offline && process.env.npm_config_cache) || join(root, "npm");

export class Problem extends Error {}
export function requireSafe(ok) {
  if (!ok)
    throw new Problem(
      "请使用仓库和同步区外的独立物理目录，拒绝链接或不明文件（macOS 请用 /private/tmp 代替 /tmp）"
    );
}
export const stat = (p) => fs.lstatSync(p, { throwIfNoEntry: false });
const id = (p) => {
  const s = fs.lstatSync(p, { bigint: true });
  return String(s.dev) + "-" + s.ino;
};
const read = (p) => fs.readFileSync(p, "utf8");
const inside = (parent, child) =>
  child === parent || child.startsWith(parent + "/");
const bare = (p) =>
  ["HEAD", "objects", "refs"].every((name) => stat(join(p, name)));

function checkPath(path) {
  const project = dirname(import.meta.dirname);
  requireSafe(
    isAbsolute(path) &&
      !inside(project, path) &&
      !inside(path, project) &&
      !/[\x00-\x1f:]/.test(path) &&
      !path.split("/").some((s) => s === "." || s === "..") &&
      !path.includes("//") &&
      dirname(path) !== "/" &&
      path !== process.env.HOME
  );
  let p = "/";
  for (const part of path.split("/")) {
    p = join(p, part);
    const s = stat(p);
    requireSafe(
      !/synologydrive|^\.git$/i.test(part) &&
        (!s || (s.isDirectory() && !stat(join(p, ".git")) && !bare(p)))
    );
  }
}

// uv uses relative links to its own archives and a zero-byte Git discovery
// barrier. A venv's interpreter links must match those recorded after sync.
function scan(dir, links = {}) {
  const files = [];
  if (!stat(dir)) return files;
  requireSafe(stat(dir).isDirectory() && !bare(dir));
  for (const name of fs.readdirSync(dir).sort()) {
    const p = join(dir, name);
    const s = stat(p);
    requireSafe(!/synologydrive/i.test(name));
    if (name.toLowerCase() === ".git")
      requireSafe(
        /^sdists-v\d+\/\.git$/.test(relative(uvCache, p)) &&
          s.size === 0 &&
          s.isFile()
      );
    if (s.isDirectory()) files.push(...scan(p, links));
    else if (s.isSymbolicLink()) {
      if (inside(uvCache, p))
        requireSafe(inside(join(uvCache, "archive-v0"), fs.realpathSync(p)));
      else if (inside(join(root, "python"), p))
        requireSafe(inside(join(root, "python"), fs.realpathSync(p)));
      else if (relative(root, p) === "venv/lib64")
        requireSafe(
          fs.readlinkSync(p) === "lib" && stat(join(dir, "lib"))?.isDirectory()
        );
      else
        requireSafe(
          /^venv\/bin\/python(3(\.12)?)?$/.test(relative(root, p)) &&
            links[basename(p)] === fs.readlinkSync(p)
        );
    } else {
      requireSafe(s.isFile() && s.nlink === 1);
      files.push(p);
    }
  }
  return files;
}

const owner = join(root, ".lonewolf-try");
const lock = join(root, ".running");
export function ownRoot() {
  requireSafe(
    process.env.HOME &&
      isAbsolute(process.env.HOME) &&
      !inside(root, process.env.HOME)
  );
  checkPath(root);
  for (const [cache, name] of [
    [uvCache, "uv"],
    [npmCache, "npm"],
  ]) {
    checkPath(cache);
    if (cache !== join(root, name)) {
      requireSafe(
        !inside(cache, root) &&
          !inside(root, cache) &&
          !inside(cache, process.env.HOME)
      );
      requireSafe(
        !stat(cache) ||
          !fs.readdirSync(cache).length ||
          stat(join(cache, name === "uv" ? "CACHEDIR.TAG" : "_cacache"))
      );
      scan(cache);
    }
  }
  requireSafe(!inside(uvCache, npmCache) && !inside(npmCache, uvCache));
  fs.mkdirSync(root, { recursive: true });
  requireSafe(
    stat(root).uid === process.getuid() && !(stat(root).mode & 0o022)
  );
  if (!fs.readdirSync(root).length)
    fs.writeFileSync(owner, JSON.stringify({ root: id(root) }), { flag: "wx" });
  requireSafe(stat(owner)?.isFile() && stat(owner).nlink === 1);
  const record = JSON.parse(read(owner));
  requireSafe(record.root === id(root));
  if (stat(lock))
    throw new Problem(
      "试用目录正在使用或上次意外中断，请停止旧服务或换一个全新目录"
    );
  scan(root, record.links);
  for (const d of [
    "data-demo",
    "data-m3",
    "venv",
    "ui",
    "tmp",
    "uv",
    "npm",
    "python",
  ])
    requireSafe(!stat(join(root, d)) || stat(join(root, d)).isDirectory());
  fs.writeFileSync(lock, String(process.pid), { flag: "wx" });
  process.on("exit", () => fs.unlinkSync(lock));
}

export function recordInterpreter() {
  const links = {};
  for (const name of ["python", "python3", "python3.12"]) {
    const path = join(root, "venv/bin", name);
    if (stat(path)?.isSymbolicLink()) links[name] = fs.readlinkSync(path);
  }
  scan(join(root, "venv"), links);
  fs.writeFileSync(owner, JSON.stringify({ root: id(root), links }));
}

export function digest(files, base) {
  const hash = createHash("sha256");
  for (const f of files) {
    const path = join(base, f);
    requireSafe(stat(path)?.isFile());
    hash
      .update(JSON.stringify([f, stat(path).size]))
      .update(fs.readFileSync(path));
  }
  return hash.digest("hex");
}

export function assets(dir, built = false) {
  const manifest = join(dir, ".assets");
  const files = scan(dir)
    .filter((p) => p !== manifest)
    .map((p) => relative(dir, p));
  if (!files.length) return "";
  if (built) fs.writeFileSync(manifest, JSON.stringify(files), { flag: "wx" });
  else {
    requireSafe(stat(manifest)?.isFile());
    const known = JSON.parse(read(manifest));
    requireSafe(files.every((f) => known.includes(f)));
  }
  requireSafe(
    files.every((f) => /^(index\.html|assets\/[\w-]+\.(js|css))$/.test(f))
  );
  return files.includes("index.html") &&
    files.some((f) => f.endsWith(".css")) &&
    files.some((f) => f.endsWith(".js"))
    ? digest(files, dir)
    : "";
}

function identity(dir, mode) {
  const db = join(dir, "workbench.sqlite");
  requireSafe(stat(db)?.isFile() && stat(db).size > 0);
  const fixed = scan(dir)
    .map((p) => relative(dir, p))
    .filter((f) => !/^(web\/|rules\/|workbench\.sqlite$|\.demo$)/.test(f));
  return JSON.stringify({
    mode,
    dir: id(dir),
    db: id(db),
    fixed: digest(fixed, dir),
  });
}
export function mark(dir, mode) {
  fs.writeFileSync(join(dir, ".demo"), identity(dir, mode), { flag: "wx" });
}
export function checkData(dir, mode) {
  if (!stat(dir)) return;
  requireSafe(
    stat(join(dir, ".demo"))?.isFile() &&
      read(join(dir, ".demo")) === identity(dir, mode)
  );
  assets(join(dir, "web"));
  for (const d of fs.readdirSync(dir, { recursive: true })) {
    if (stat(join(dir, d)).isDirectory())
      requireSafe(
        [
          "web",
          "web/assets",
          "inbox",
          "cache",
          "memory",
          "memory/supply_chains",
          "reports",
          "rules",
          "rules/versions",
        ].includes(d)
      );
  }
  for (const file of scan(join(dir, "rules")))
    requireSafe(
      /^rules\/(active\.yaml|catalog\.json|versions\/\d+\.\d+\.\d+\.yaml)$/.test(
        relative(dir, file)
      )
    );
}
