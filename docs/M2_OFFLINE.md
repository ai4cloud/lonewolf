# LoneWolf M2 本地工作台

使用合成样本，所有 API 测试经禁网 TestClient 运行。生产构建只用本机资源。本轮另用离线 Chromium 拦截请求，将页面、脚本和 JSON 通过管道转给 TestClient，无需开端口。

## 隔离环境

使用 Python 3.12、uv、Node 22。在项目根目录执行。所有命令使用本机已有公开依赖和脱敏样本。以下 macOS 路径是本机本轮临时缓存，重启失效后用等价离线缓存替换。仅对新建的临时环境执行复制步骤。

```sh
export T="$(mktemp -d /private/tmp/lwm2.XXXXXX)"
export TMPDIR="$T" PYTHONDONTWRITEBYTECODE=1 UV_OFFLINE=true UV_NO_CONFIG=true
export UV_PROJECT_ENVIRONMENT="$T/venv" UV_CACHE_DIR="$T/uv" RUFF_CACHE_DIR="$T/ruff"
export LONEWOLF_DATA_DIR="$T/data" LONEWOLF_DUCKDB_PYTHON="$HOME/miniconda3/bin/python3.10"
export LONEWOLF_OFFLINE=true LONEWOLF_MOCK=true ZSXQ_ENABLED=false ANNOUNCEMENT_FETCH_ENABLED=false NOTIFIER_CHANNEL=none
export npm_config_offline=true npm_config_userconfig=/dev/null npm_config_audit=false npm_config_fund=false npm_config_logs_dir="$T/logs"
cp -R /private/tmp/lwm2.WW6FCM/uv "$UV_CACHE_DIR"
export npm_config_cache="$T/npm-cache" npm_config_update_notifier=false
cp -R /private/tmp/lwm2.WW6FCM/official "$npm_config_cache"
uv sync --locked --offline
export PATH="$T/venv/bin:$PATH"
"$LONEWOLF_DUCKDB_PYTHON" -IB -c 'import duckdb;print(duckdb.__version__)'
```

Python 使用 `pyproject.toml` 和 `uv.lock`。主环境内的 DuckDB 1.2.1 可直接读行情。上面指定的同版本独立解释器供原 M1b 写入和缺模块时只读兜底。没有单独解释器时把 `LONEWOLF_DUCKDB_PYTHON` 改为 `$T/venv/bin/python`。本轮验证使用 uv 0.12.15、Python 3.12.9 和 Node 22.21.1、npm 10.9.4。依赖预取仅使用 PyPI 和 npm 官方源。完整验证走两个全新临时目录的离线重建。

```sh
uv lock --offline --check
uv pip check --python "$T/venv/bin/python"
pytest -q
node --test tests/opencli.test.mjs
ruff check --config pyproject.toml backend tests
ruff format --config pyproject.toml --check backend tests
git diff --check
```

## 前端与启动

`frontend/package-lock.json` 固定直接和传递依赖。将源码复制到临时目录，避免在 Git 树内创建 node_modules、构建产物及工具缓存。首次预取时 npm 10 在自动解析可选 peer 时异常，生成锁使用了 `--legacy-peer-deps`。按已提交锁文件从完整离线缓存复建时不需要此选项，也不运行安装脚本。

```sh
cp -R frontend "$T/ui"
(cd "$T/ui" && npm ci --offline --ignore-scripts && npm run typecheck && npm run lint && npm test && npm run build)
```

`npm run lint` 使用 ESLint、typescript-eslint 和 Prettier 直接检查源文件。Vite 插件调用 Tailwind 的 compile API 生成本地样式。构建后自动运行 `verify.mjs` 检查入口、脚本与样式中引用的外部资源。前端测试用 jsdom 和模拟的 fetch，禁止网络连接。完整构建成功后才复制资源。缺少 web 目录时 API 可独立运行，首页返回 503。演示仅对全新空目录运行一次，Web 启动须在允许本机回环监听的环境中手动执行。

```sh
lonewolf m1b-demo
python -c 'from pathlib import Path
import os,shutil
from backend.store import Data,safe_path
src=safe_path(Path(os.environ["T"])/"ui/dist")
for p in src.rglob("*"): safe_path(p)
shutil.copytree(src,Data().path("web"))'
lonewolf web --host 127.0.0.1 --port 8765
```

浏览器仅访问 `http://127.0.0.1:8765/`。所有页面、脚本和接口采用同源策略。禁网验收只使用 TestClient，无需监听端口。请只在受信任的单用户环境运行，避免与其他写文件的进程共享数据根。

## 操作与数据口径

- 作战室通过 `GET /api/runs` 选择日期、时段和版本组合。详情 `GET /api/runs/{run_id}` 保留四栏简报、待核、原文和反证。原文只进入文本节点，旧 HTML 不从 Web 托管。反馈调用 `POST /api/feedback`，例如 `{"run_id":"批次编号","event_id":"batch","action":"missed","detail":"模拟线索","seconds":23}`。事件卡使用该批实际事件编号。相同对象覆盖，秒数按整批最后一次提交计。`GET /api/stats` 与 `lonewolf stats` 共用统计函数。
- K 线调用 `GET /api/runs/{run_id}/chart/{ticker}`。选中批次决定信号日，价格取当前发布的前复权日线。只画实际交易日，样本不足的均线为 null。上下沿按 YAML 中 5% 参数计算，MA888 为 100 时下沿 95，上沿约 105.263。Web 首选当前 Python 原生 DuckDB，缺模块时使用独立解释器 1.2.1。仅固定查询、短连接、只读。盘后写入仍由原有批处理负责。
- 账本调用 `GET /api/runs/{run_id}/ledger`。按事件配对，分别统计全部观察与精选，等待记录保留在总数内，单列等待数。次日停牌、一字涨停、退市或错过开盘均不顺延。中途停牌跳过，终点停牌标记 STALE，缺失或退市无估值。执行、信号收盘路径、次日开盘路径独立展示。冻结输入按原规则版本回放。
- 持仓使用 `GET /api/portfolio`、`POST /api/trades`、`PUT /api/trades/{id}`、`DELETE /api/trades/{id}`。买入可选同股已有事件编号。按日期再按流水号重放，数量为整数股，金额以元计，最多六位小数。内部用分数精确计算，输出循环小数以 Decimal 精度显示。买入费用进成本，卖出按移动平均成本释放并扣卖出费。送股填新增股数，分红填每股净现金冲减成本。行情复权不自动生成持仓流水。
- `POST /api/import` 只接受 JSON 数组或 `{"csv":"..."}` 的 CSV 字符串。整批原子校验，无服务器文件路径参数。示例可直接粘贴到导入框。

```csv
ticker,day,action,quantity,price,fee,event_id
000001,2026-12-16,BUY,100,10,1,
000001,2026-12-17,BONUS,100,0,0,
000001,2026-12-18,DIVIDEND,0,0.1,0,
```

## 批次摘要与股票简称

- 作战室批次详情附结构化简报与帖子去向。费用以元为单位，用十进制字符串返回。日额包括同一计费日的批次消费及独立探测等已记账费用，优先用精确金额，早期记录以原始金额列的十进制表示参与汇总。历史批次缺少来源或预算证据时显示待核。
- 现有东财风险同步成功解析官方简称后，批处理按交易日保存简称。Web 读取该批次可用的官方简称、本批原文或公告中的明确标注、[随包静态简称表](../backend/stock_names.LICENSE.md)。股票简称不参与任何筛选。
- 图表在同一个时间轴画成交量和前复权日线。图表接口的 `amount_wan` 为成交额（万元），`volume` 沿用行情层的成交量（股）。关联事件按选中批次和代码显示。

## 同批持仓体检

持仓页按选中批次自动通过 `GET /api/runs/{run_id}/health` 读取仍有效的已有体检。没有可复用记录时返回 `null`。点击“重新体检”才进行写入。`POST /api/runs/{run_id}/health` 接受空 JSON 对象。新增、编辑、删除或批量导入成功后，页面立即清除旧报告，之前发出的体检请求即使迟到也不能覆盖当前页面。直接在同批重新体检即可看到截至批次日期的最新流水。外部行情和风险数据更新后也需再次点击体检。

- **复用与更新**。同一批次只留一条体检结果。每次按日期、流水号重放截至当日的全部流水，包含已平仓记录和事件关联。把价格和费用统一为规范小数，连同该批反证、关联信号、风险日期及持仓风险、适用日线日期与收盘价及复权因子、停牌状态、基准日历覆盖与交易日、规则版本和相关阈值生成 SHA-256 指纹。计算和指纹共用本次读取的数据。指纹相同直接返回，完全不改写体检表。补录、修订、数据缺失或恢复使指纹变化时，重新计算并更新原行。批次日以后的流水不参与。
- **交易日**。按 `regime.benchmark_index` 指定的沪深 300 在 `wb_index_daily` 的去重交易日计数，建仓日不计。盘后计至当日，盘前只计到前一个交易日。个股停牌不扣减市场交易日。持有天数严格大于 `time_invalidation_days` 才提示超期，默认 10 个交易日不报，第 11 个交易日报。盘前和盘后均要求基准日历最早日期不晚于建仓日、最晚日期不早于批次日。缺库、缺基准或首尾覆盖不足时 `age=null`，页面显示“持有 待核 交易日”和“行情待核”，不按自然日估算。覆盖范围内只认已发布的交易日序列，不用工作日推测缺失日期。
- **独立预警**。盘前只取批次日之前的有效收盘，盘后取当日或明示缺口。信号日止损按当前前复权信号收盘与冻结收盘之比换算，使用 Decimal 分别比较 ATR 和结构止损，响应展示才转换精度。自主持仓无信号时明示。日历缺口不抑制可独立判断的反证、风险与价格告警。解禁按未来 30 自然日逐笔累计严格大于 5%。无当日风险缓存提示待核。公告只经测试注入，离线环境不会主动采集。
- **旧库兼容**。Web 打开旧库时保持原结构。缺列的旧库仍可手动体检。离线批处理或恢复维护补齐可空的 `input_fingerprint` 后，首次手动体检建立指纹，之后可复用。不会重写历史批次、冻结快照、观察或结算。
- 唯一生效规则来自 `config/rules.yaml`。未接入真实行情、私域、模型、推送、实盘或 M3。

## 备份和恢复

```sh
lonewolf backup demo_01
lonewolf restore demo_01 "$T/recovered"
LONEWOLF_DATA_DIR="$T/recovered" lonewolf stats
```

备份仅在 `$LONEWOLF_DATA_DIR/backups/demo_01` 下生成，名称只允许字母数字、下划线和连字符。按批处理的锁顺序获取 SQLite 写保留锁及行情共享锁，使用另一连接执行 Online Backup，复制已发布 DuckDB，核对并归档历史 HTML/TXT。无行情时清单不含 DuckDB。只备份业务库、行情库和报告，不含收件箱、附件缓存、密钥、Web 静态资源或依赖。清单格式版本和逐文件 SHA-256 用于检测损坏，不能认证来源。恢复仅接受受信任备份，目标须为独立绝对路径、空目录或不存在。普通文件和非空目录均报 ValueError，拒绝同步区、Git 树、链接、路径穿越和嵌套数据根。校验通过后整体改名发布。使用恢复目录启动 Web 前需重新放置已验证的前端资源。未模拟跨库断电事故。

## 验收定位

在仓库根运行 `pytest -q tests/test_m2.py -k m201`，替换筛选词可分项重跑。

| TC | 筛选词或命令 | 检查 |
|---|---|---|
| 01 | m201 | 地址、同源、CSP、敏感异常、静态及 SQLite 路径 |
| 02 | m202 | 四栏、零跌停、证据、盘前两版和冻结回放 |
| 03 | m203 | 发布期间短读、887/888、非对称带、双止损 |
| 04 | m204 | 配对与边缘池、五窗口、停牌估值、两轨路径、拒绝改删 |
| 05 | m205 | 流水、JSON/CSV、费用与送转、分红、超卖回滚 |
| 06 | m206 | 反证、除权精度、同批变更与无写入复用、交易日边界、数据恢复、旧库迁移 |
| 07 | m207 | 反馈覆盖、跨批拒绝、CLI 统计比对 |
| 08 | m208 | 备份、异目录回放、篡改与路径拒绝 |
| 09 | npm run typecheck / lint / test / build | 在隔离 UI 目录逐条运行，构建包含外部资源检查 |
| 10 | m210 与上文全量回归 | 排序、比值溢出、交易所映射，另见 m204 与 test_m1b10_rolling_and_actions |
