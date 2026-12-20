import { readFileSync, readdirSync } from "node:fs";
const html = readFileSync("dist/index.html", "utf8");
if (
  !/<script[^>]*src="\/assets\/[\w-]+\.js"/.test(html) ||
  !/<link[^>]*href="\/assets\/[\w-]+\.css"/.test(html)
)
  throw Error("未生成本地脚本或样式");
for (const file of readdirSync("dist", { recursive: true }).filter((f) =>
  /\.(js|css|html)$/.test(f)
)) {
  const text = readFileSync("dist/" + file, "utf8");
  if (
    /(?:src\s*=|href\s*=|url\(|@import\s+|fetch\(|import\()\s*["']?(?:https?:)?\/\/|unpkg\.com|jsdelivr\.net|cdnjs\.|fonts\.googleapis/i.test(
      text
    )
  )
    throw Error(file + " 包含外部资源");
}
