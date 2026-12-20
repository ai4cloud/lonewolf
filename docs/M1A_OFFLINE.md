# M1a 离线阅读验证

本阶段使用合成材料。命令行只读显式允许的环境变量，不加载 dotenv，不连接浏览器、模型或通知服务。星球和公告默认关闭，通知默认 none。即使启用开关，外部调用也必须由测试宿主注入。离线和模拟开关只接受开启状态。

## 快速复现

需要 Python 3.12、uv 和 Node 22。以下命令在仓库根目录执行。首次准备开发环境需要从公开 PyPI 获取锁定依赖，已缓存时可直接用 offline 模式。macOS 示例将工具环境、临时文件和数据区隔离。

```sh
export LW_TMP="$(mktemp -d /private/tmp/lonewolf.XXXXXX)"
export UV_PROJECT_ENVIRONMENT="$LW_TMP/venv" UV_CACHE_DIR="$LW_TMP/uv" RUFF_CACHE_DIR="$LW_TMP/ruff"
export TMPDIR="$LW_TMP" PYTHONDONTWRITEBYTECODE=1 LONEWOLF_DATA_DIR="$LW_TMP/data"
uv --no-config sync --locked
uv run --offline --locked pytest -q
uv run --offline --locked ruff check --config pyproject.toml backend tests
uv run --offline --locked ruff format --config pyproject.toml --check backend tests
node --test tests/opencli.test.mjs
mkdir -p "$LONEWOLF_DATA_DIR/inbox"
printf '%s\n' '000001 模拟中标项目甲' > "$LONEWOLF_DATA_DIR/inbox/demo.md"
uv run --offline --locked lonewolf run
```

打开最后一行输出的本地 HTML。点击卡片的有用、噪音或漏报补录，再点导出反馈 JSON。启动 `uv run --offline --locked lonewolf feedback`，在标准输入粘贴一行后回车。用 `uv run --offline --locked lonewolf stats` 查看按批次日期归集的阅读秒数、输入量、反馈和漏报数，加 `--run-id` 可限单批。阅读时间从打开页面计至导出，重复导入同一批按条目更新，有用率为有用数除以有用与噪音数之和，分母为零时返回 null。

同一天、同一时段、同一版本重跑只读取冻结结果。新增材料使用 `lonewolf run --version 2`，盘前补扫使用 `lonewolf run --session morning`。所有原文、关注与持仓代码、证据、反馈及冻结的 HTML 和简报均保存在数据区 workbench.sqlite，报告副本位于 reports/。不覆盖旧文件。使用专用非同步目录，禁止与不可信写入者共用。原图仅清理本程序登记的缓存，在下次新批次执行满 30 天清理，文本证据保留。

## 模拟接口和取舍

- 使用 `backend.pipeline.execute(now=..., settings=..., ports=...)`。时钟必须带时区，批次按上海日期去重。测试的 `tests/conftest.py` 提供合成输入、模拟翻页和临时目录。两个 OpenCLI 扩展各导出 `register(cli, getText)`，由宿主提供注册函数与原始文本响应。不要提前对响应做 JSON 解析。未安装到用户 OpenCLI 目录。
- 续跑优先从上次中断游标补到重叠窗，完成后只推进至该轮原始上界，之后的新增留给下一批。游标不动时保留缺口，从首页重新覆盖。只有时间游标且同毫秒超过整页时，无法仅凭时间证明完整性。
- `Ports` 的 OCR、视觉兜底、有道、文件、公告及通知均为注入接口。公告按候选和关注、持仓并集查询，已精研和待核事件按聚类窗继续跟踪。模拟公告以 `Announcement` 校验，只有正式正文并带定位才支持正式披露核验。可检索 PDF 与 XLSX 使用 PyMuPDF 与 openpyxl，扫描件空页、未支持的附件正文等进入待核。
- 模拟初筛与故障回退按 YAML 中的基础分、标签乘数、券商覆盖权重相乘，上限 100。基础分为本阶段实现假设，未做样本校准。关键词模拟只识别首个代码及主要事项，复杂多主体需要人工复核。事件精选只展示精研完成且通过来源核验的材料。背景、图谱和传闻不进入精选。
- `Standard` 组装标准 chat completions 和严格 JSON Schema，由模拟 transport 返回 choices 和 usage（total_tokens、测试计费元数据 cost_cny）。每次先检查调用费用上界，超时或无法确认用量按上界保守计入。只支持两家标准端点。图片钩子仅供本机模拟，不承担真实模型计费。通知模拟只使用固定栏名和汇总计数。接收方格式校验无法证明账号归属。
- 合成验收不衡量真实减负比例、召回率或收益。未接入实盘、行情技术筛选、守护调度、真实外发或任何 M1b 及后续阶段功能。

## 自动验收索引

每行可用 `pytest -k tcNN` 单独选择，JS 命令见上。

| 编号 | 入口 | 断言 |
|---|---|---|
| TC-01 | opencli.test.mjs、test_sync.py | 两个扩展，正文及嵌套长 ID 经 JS 到 SQLite TEXT |
| TC-02 | test_sync.py | 置顶、同毫秒、五分钟重叠、429、1059、登录、断网、停滞、异常响应、15 页与第 301 条 |
| TC-03 | test_sync.py | 双版留存与重复同步幂等 |
| TC-04 | test_events.py | 五标签、共享富化、全文附件、OCR、缓存、未读及四种 inbox 格式 |
| TC-05 | test_events.py | 四类、六词、分数、三天跨批、同源去重和撤销父链 |
| TC-06 | test_events.py | 查询并集、仅公告取消、历史冻结 |
| TC-07 | test_events.py | 单日 15 次、分级、标题和无定位限制、事实反证分列 |
| TC-08 | test_events.py | 空批、四栏、锚点及全量去向 |
| TC-09 | test_boundaries.py | 标准端点、预算、超时、非法 JSON、无效引用和全故障 |
| TC-10 | test_boundaries.py | 禁网、目录逃逸、目标校验、脱敏与不可信指令 |
| TC-11 | test_boundaries.py | 使用 Node 模拟 DOM 执行报告脚本，经 CLI 落库、重入统计及通知故障 |
