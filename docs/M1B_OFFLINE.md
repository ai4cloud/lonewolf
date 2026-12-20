# LoneWolf M1b 离线复现

本阶段只用脱敏合成输入。盘后和盘前由调用者传入时钟触发，未安装定时任务。默认 `LONEWOLF_OFFLINE=true`、`LONEWOLF_MOCK=true`、`ZSXQ_ENABLED=false`、`ANNOUNCEMENT_FETCH_ENABLED=false`、`NOTIFIER_CHANNEL=none`。演示显式注入两家虚构署名材料的模拟翻页器，不读取真实账户、行情或模型。旧入口 `lonewolf run` 继续只运行 M1a。

## 本机复现

在仓库根目录运行。准备 Python 3.12、uv、Node 22、已有的 M1a 离线 uv 缓存和独立的 DuckDB Python 解释器。主环境按 `uv.lock` 安装。独立进程所需版本见 `config/duckdb-requirements.txt`，本机已装在 Python 3.10 中。也可用已有本地 wheel 和 `uv pip install --offline --no-index --find-links "$WHEELS" --python "$LONEWOLF_DUCKDB_PYTHON" -r config/duckdb-requirements.txt` 装入单独的临时虚拟环境。以下缓存源为本机本次核验使用的工具缓存，临时目录失效后需指定仍可用的等价离线缓存。

```sh
export LW_TMP="$(mktemp -d /private/tmp/lwm1b.XXXXXX)"
export TMPDIR="$LW_TMP" PYTHONDONTWRITEBYTECODE=1 UV_OFFLINE=true UV_NO_CONFIG=true
export UV_PROJECT_ENVIRONMENT="$LW_TMP/venv" UV_CACHE_DIR="$LW_TMP/uv" RUFF_CACHE_DIR="$LW_TMP/ruff"
export LONEWOLF_DUCKDB_PYTHON="$HOME/miniconda3/bin/python3.10"
export LONEWOLF_DATA_DIR="$LW_TMP/acceptance"
mkdir -p "$UV_CACHE_DIR"
cp -R /private/tmp/lw.q4krwM/cache/. "$UV_CACHE_DIR"/
"$LONEWOLF_DUCKDB_PYTHON" -IB -c 'import duckdb; print(duckdb.__version__)'
uv sync --locked --offline
uv run --offline --locked lonewolf m1b-demo
uv run --offline --locked pytest -q
node --test tests/opencli.test.mjs
uv run --offline --locked ruff check --config pyproject.toml backend tests
uv run --offline --locked ruff format --config pyproject.toml --check backend tests
git diff --check
```

演示只接受全新空数据目录。再次演示先执行 `export LONEWOLF_DATA_DIR="$(mktemp -d "$LW_TMP/demo.XXXXXX")"`。预期简报显示合成交易日 2026-12-18，OFFENSE，000001 入选，000002 被 MA888 和 MA20 拦截。最后一行给出本地 HTML。真实库、同步区、仓库及路径链接均不应用作演示目录。测试各自使用外部临时子目录，socket 连接、DNS、UDP 发送均被禁止。

```sh
uv run --offline --locked python -c 'from backend.store import Data; from backend.adapters.market import read_market; print({k:len(v) for k,v in read_market(Data()).items()})'
sqlite3 -readonly "$LONEWOLF_DATA_DIR/workbench.sqlite" 'select arm,ticker,pool,state,signal_score,ma888_bonus,total_score,atr_stop,structural_stop,signal_close,next_open,execution from observation order by arm,ticker'
```

单日演示里 `next_open` 留空。运行 `uv run --offline --locked pytest -q -k m1b10` 可复现 6 个标的、两组、五个市场交易日窗口共 60 条结算。

## 输入、版本和边界

- 调用 `backend.pipeline.execute(technical=True, now=..., ports=..., settings=..., session_type="close", report_version=1)`。上海时间 17:30 起并行准备行情、风险和事件。传 `run_date="YYYY-MM-DD"` 表示补跑。每日限额和完整风险缓存存于 `sourceday`。行情未就绪仅封存事件摘要，后续同日更高版本可继承相同规则下尚未筛选的精研事件。08:30 起 `session_type="morning"` 只处理新增反证或精研事件，无增量返回 `None`，不会改昨晚账本。相同日期、时段、版本直接读取封存结果。调用者按交易日历提供日期和新版本号。
- `Ports.market(day)` 提供 `code=0,data=...` 或 4001 及 `reason`。短限流按 1、2、4 秒模拟退避，日限额停调并用 `backup(day)` 整批替代。2004 直接拒绝。`risk_page(start,end,page)` 每日四页，模拟时钟 `sleep` 记录间隔。每股记录包含 ST 状态、停复牌状态、当期预告和逐笔解禁，区间为未来第 1 至 30 个自然日。空列表代表已知无解禁，缺字段和异常均待核。个股均额单位为万元。全 A 日成交额 `turnover_billion` 和 20 日均额 `avg20` 的输入单位均为十亿元（billion 元）。若上游提供元，接入时两者均除以 10⁹。阈值比较、均额比、DuckDB 和快照均使用规范化输入，简报与 HTML 展示成交额时乘 10 换算为亿元。
- `backend/demo.py` 给出规范化样例。`validate` 是注入的上游校验结论，还会检查日期、覆盖集合、数据类型和价格关系。每批提供完整滚动行情、累计复权因子、基准交易日历、当日全 A 汇总与 20 日均额。`v_daily` 保留停牌和退市状态，`v_daily_qfq` 按当日累计因子除以末日累计因子调整价格，成交量为股。`v_symbol` 提供代码和交易所映射。工作表使用 `wb_` 前缀。DuckDB 独占写入数据区临时副本，短连接只读回验，成功后原子替换。写入异常保留旧库。SQLite 和 DuckDB 各自有事务边界，未验证跨库断电恢复。
- 市场温度先校验数据。全 A 成交额和 20 日均额为有限正数，涨停和跌停家数均为非负整数，缺失、布尔值或异常值均暂停技术精选和结算。成交额与均额之比、沪深 300 收盘与 MA20 的比较使用 Decimal。有效数据先判防守，再判进攻，其余为中性。成交额 ≤ 6500 亿元（`max_turnover_billion: 650.0`）仅提示低成交，不独立触发防守。进攻要求成交额 ≥ 9000 亿元（`min_turnover_billion: 900.0`）且其他条件全部达标。宏观背景不入分。涨幅锚点为 T−10 收盘，MA20 含当日，均量和突破前高均不含当日。突破后的五根有效 K 线冷却。ATR14 使用最近 14 根真实波幅的算术平均。
- 跌停家数为零时正常发布行情。若有涨停，涨跌停比满足进攻的比值条件，仍需其他进攻条件同时达标。若两者均为零，比值不触发防守也不满足进攻。两种情况都保留指数跌破 MA20 且封板率不高于 0.50 时优先防守的判断。DuckDB 的 `limit_ratio` 存 NULL，快照为 JSON null，简报和 HTML 显示 `50/0（无跌停）` 或 `0/0`。有跌停时按实际比值判断。
- 收盘等于 MA888 优先归入贴线中性。仅昨日破位后收复必须收盘严格高于开盘。日内点刹默认至少 893 根有效 K 线，前 5 根收盘逐日不低于各自的 MA888，前 5 根最高收盘须严格高于今日 MA888 的 1.01 倍，今日最低价须触及或低于该上沿。今日须收阳，或在收阴、十字星时满足有效长下影。下影必须为正、至少为实体的 2 倍、严格长于上影且至少占全天振幅的 50%。点刹加 22 分，仅豁免 MA20 趋势。
- `snapshot.inputs` 在 Layer 2 后保存原始证据引用、价格序列、特征、排雷结果与规则版本。SQLite 禁止更新和删除快照。两组并行读同一份冻结输入，按总分、正式披露优先、事件分、代码排序。`observation.pool` 区分 PICK、EDGE、BLOCKED 和同股重复 DUPLICATE。B 组没有结构止损和 MA888 动作。
- `signal_close` 和 `next_open` 保留各自当时的价格。`settlement` 以沪深 300 日历和同起点基准计算简单收益差，使用结算批次同一复权口径，收益和回撤以小数表示。MFE、MAE 用日高低，峰值回撤用收盘路径。观察用的止盈 10% 和止损 5% 仅用于识别双触，不推断成交顺序。次日未成交不顺延，缺交易价格保留状态和分母。未模拟滑点、费用和交易执行。
- 规则由 2.0.0 升至 2.1.0，本轮零跌停和点刹判定修订为 2.1.1。原 TC05 只更新了版本字符串，保留精确相等检查。`fallback_base_scores` 仅用于模拟与故障兜底。单一卖方加未知出处不升级，同机构按一家计。来源签名沿用 M1a 文本识别，无法证明真实机构身份。

## 自动验收索引

用 `pytest -k step0` 或 `pytest -k m1b06` 等筛选，完整测试名可用 `pytest --collect-only -q` 获取。

| 范围 | 用例数 | 主要断言 |
|---|---:|---|
| Step 0 | 7 | 署名、公告明细、脱敏、置顶和 60 秒边界 |
| TC-M1B-01 | 5 | 十年视图、因子、停牌、未就绪 |
| 02 | 2 | 限流、降级、2004、签名链接 |
| 03 | 10 | 分页缓存、逐笔解禁、均额与异常 |
| 04 | 51 | 温度等号和优先级、成交额单位、低成交提示、零跌停、非法数值、精度、发布和结算 |
| 05 | 4 | 三档涨幅、乖离、派发及均量 |
| 06 | 6 | 历史、等线、非对称上下界、持续天数 |
| 07 | 19 | 点刹两分支、长下影和逐日均线边界、豁免与硬拦截、双组差异 |
| 08 | 3 | 977/978、蓄势、放量、突破、冷却及双止损 |
| 09 | 3 | 快照、排名、边缘池、简报与风险优先 |
| 10 | 1 | 双轨跨日集成、基准、回撤、路径、除权及分母 |
| 11 | 5 | 时段、重入、补跑、故障发布、DuckDB 子进程根目录和不可变快照 |
| 12 | 3 | 隔离、CLI 和隐私，加全套 M1a 47 Python 与 2 Node |

只验证本地模拟契约和合成交易日。未运行官方 marketdb 客户端、真实交易所日历、全市场容量测试、真实接口或远端 CI。未验证投资收益。本项目仅作为个人本地投研辅助、信息整理与复盘学习工具，不包含任何自动实盘下单功能，不构成任何投资建议。
