# Batch 1 · 用 DeepSeek 或智谱标准 API 阅读本地研报

仅限个人专用的非同步目录。仅放有权外送的研报，文件名也要检查。真实模型会收到脱敏后的文件名和正文，精研还会收到同类且已生效的获批复盘条文，用于参考反证。事实仍须逐字锚定当批原文。自动过滤可能遗漏敏感信息。行情、东财、公告、星球、有道、OCR、通知和交易均不启用。普通 `lonewolf run` 和 `scripts/try.sh` 保持离线模拟。

## 一次配置

在仓库根目录使用 Python 3.12、uv 和已准备的离线依赖缓存。以下命令在临时目录安装命令行工具，保留已有配置。

```sh
export LONEWOLF_DATA_DIR="$HOME/.local/share/lonewolf"
export UV_PROJECT_ENVIRONMENT="$(mktemp -d)/venv"
uv sync --locked --offline
export PATH="$UV_PROJECT_ENVIRONMENT/bin:$PATH"
umask 077
mkdir -p "$LONEWOLF_DATA_DIR/inbox"
cp -n config/.env.example "$LONEWOLF_DATA_DIR/.env"
chmod 600 "$LONEWOLF_DATA_DIR/.env"
```

下面两套是独立的 Batch 1 配置。选择一套写入 `$LONEWOLF_DATA_DIR/.env`，或替换模板中的同名项。把 `FAST_LLM_API_KEY` 的占位符换成所选供应商的标准 Key，精研 Key 留空复用。两阶段使用不同供应商时，各自填写标准 Key。不要把密钥写入 shell、命令行或仓库。

### A · DeepSeek 官网标准 API

```dotenv
LONEWOLF_OFFLINE=true
LONEWOLF_MOCK=true
ZSXQ_ENABLED=false
ZSXQ_VISION_ENABLED=false
ANNOUNCEMENT_FETCH_ENABLED=false
NOTIFIER_CHANNEL=none
FAST_LLM_BASE_URL=https://api.deepseek.com
FAST_LLM_API_KEY=your_deepseek_api_key
FAST_LLM_MODEL=deepseek-chat
REASONING_LLM_BASE_URL=https://api.deepseek.com
REASONING_LLM_API_KEY=
REASONING_LLM_MODEL=deepseek-reasoner
DAILY_LLM_BUDGET_CNY=10.0
```

地址必须精确填写为 `https://api.deepseek.com`，不能加 `/v1` 或尾斜杠。旧 API 名称 `deepseek-chat` 和 `deepseek-reasoner` 已停用，LoneWolf 保留它们作为配置名。实际请求 `deepseek-flash`，前者发送 `thinking.type=disabled`，后者发送 `thinking.type=enabled`。诊断和运行前的配置检查会显示实际请求模型和思考开关，账本按所配名称记账。精研思考通常耗时更长，可将 `REASONING_LLM_MODEL` 也设为 `deepseek-chat` 以缩短耗时并降低本地估算费用。[DeepSeek 更新日志](https://api-docs.deepseek.com/zh-cn/updates/) · [思考模式](https://api-docs.deepseek.com/zh-cn/guides/thinking_mode/) · [模型与价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)

### B · 智谱标准 API

使用智谱标准 Key，禁止 Coding Plan。

```dotenv
LONEWOLF_OFFLINE=true
LONEWOLF_MOCK=true
ZSXQ_ENABLED=false
ZSXQ_VISION_ENABLED=false
ANNOUNCEMENT_FETCH_ENABLED=false
NOTIFIER_CHANNEL=none
FAST_LLM_BASE_URL=https://open.bigmodel.cn/api/paas/v4
FAST_LLM_API_KEY=your_zhipu_standard_api_key
FAST_LLM_MODEL=glm-4-flash
REASONING_LLM_BASE_URL=https://open.bigmodel.cn/api/paas/v4
REASONING_LLM_API_KEY=
REASONING_LLM_MODEL=glm-5.4
DAILY_LLM_BUDGET_CNY=10.0
```

每行一个 `名称=值`，不加引号、行尾注释或重复项。每次新开终端都要显式导出数据目录并让 `lonewolf` 在 PATH 中。只读该目录下的 .env。示例模型名仅通过格式检查，实际权限和可用性需自行核对。

## 检查和运行

```sh
lonewolf doctor
# 可选，会向两个模型各发送固定小请求，可能收费
lonewolf doctor --check-llm
# 手动把获授权的 txt、md、pdf 或 xlsx 放入数据目录的 inbox 后执行
lonewolf run --live-llm
```

静态检查不联网。doctor 返回 0 表示通过，1 表示探测失败或预算不足，2 表示本地配置或执行错误。查看数据目录 `reports/` 的 HTML 和四栏简报。相同上海日期、场次、版本会复用已有批次。当日追加材料可用 `lonewolf run --live-llm --version 2`，已完成的相同材料自动去重。建议使用独立的新数据根，避免与模拟批次混用。

默认每日预算 `DAILY_LLM_BUDGET_CNY=10.0` 元。每次尝试先预留 0.5 元。按每百万输入/输出 token 分别估算，`deepseek-chat` 为 4/8 元，`deepseek-reasoner` 为 4/16 元，其他 `deepseek-*` 回退到 30/120 元，智谱为 50/150 元。这些数值仅用于本地估算和熔断。可在 .env 中为 `FAST_LLM` 或 `REASONING_LLM` 分别追加 `_INPUT_CNY_PER_MILLION`、`_OUTPUT_CNY_PER_MILLION`、`_CEILING_CNY`，使用有限正十进制数。请按实际费率与材料长度调高预留。失败或缺用量保守按预留记费，已知超额照记，单次可能超出预算，实际费用以供应商账单为准。同一数据根内探测和重试共用预算，精研阶段每天至多 15 次。429、5xx、超时最多重试两次。预算不足保留关键词兜底和待核项。请勿清理当日账本和中断恢复用的 `cache/llm-pending`。

## 本机工作台

已有前端资源时直接运行 `lonewolf web`。首次可用 Node 22.13+ 和已备好的 npm 缓存在仓库根目录构建，保留已有 web 目录。

```sh
ui="$(mktemp -d)/ui"
cp -R frontend "$ui"
(cd "$ui" && npm ci --offline --ignore-scripts && npm run build) &&
  test ! -e "$LONEWOLF_DATA_DIR/web" && cp -R "$ui/dist" "$LONEWOLF_DATA_DIR/web"
lonewolf web
```

打开 `http://127.0.0.1:8765/`。端口占用时可指定 `lonewolf web --port 18765` 并访问对应端口。没有前端资源也可访问 `/api/runs`。
