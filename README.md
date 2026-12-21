# LoneWolf — 个人自进化 A 股波段事件投研工作台

> **当前状态**　[M1a 离线阅读与证据报告](./docs/M1A_OFFLINE.md)、[M1b 离线行情、A/B 对照与观察账本](./docs/M1B_OFFLINE.md)、[M2 本地 Web 工作台、持仓体检与恢复](./docs/M2_OFFLINE.md) 和 [M3 进化诊断、人工审批与只读 MCP](./docs/M3_OFFLINE.md) 已提供合成演示和自动化验收。真实数据接口、模型、通知、阅读效果与收益均未验证。

## 快速开始（macOS / Linux）

先装好 [uv](https://docs.astral.sh/uv/getting-started/installation/) 和 [Node.js（含 npm）](https://nodejs.org/zh-cn/download)。已有 Homebrew 可运行 `brew install uv`，已有 nvm 可运行 `nvm install 24`。推荐 Node.js 24 或更新版本，也支持 20 系列的 20.19+ 和 22 系列的 22.13+。

在项目文件夹打开终端，运行一条命令即可试用。

```sh
./scripts/try.sh
```

首次准备会按锁文件下载公开依赖，必要时由 uv 准备 Python 3.12。等浏览器打开，先看「今日作战室」的 2026-12-18 合成批次，点股票代码看 K 线。没弹窗时打开终端显示的地址，通常是 `http://127.0.0.1:8765/`。端口占用会自动顺延。按 **Ctrl+C** 停止。

- `./scripts/try.sh --m3` 打开独立的 30 组合成样本，在「进化诊断」中生成提案、人工审批或回滚。
- `./scripts/try.sh --reset` 重建默认 M1b 演示。重建 M3 用 `./scripts/try.sh --m3 --reset`。**当前模式的反馈、持仓与审批等修改会清空**，另一模式和共用依赖、构建缓存保留。平时直接重跑就能接着用。
- `./scripts/try.sh --no-open` 只显示地址，`./scripts/try.sh --port 9000` 从 9000 开始找可用端口。参数可组合，用 `./scripts/try.sh --help` 查看帮助。

工作台始终离线模拟，只监听 `127.0.0.1`，不采集真实数据、不调用外部模型、不发通知、不下单。试用文件保存在 `~/.local/share/lonewolf-try`。请用个人专属的非同步目录，不放私人文件。可将 `LONEWOLF_TRY_HOME` 设为仓库、网盘和符号链接之外的全新绝对路径，macOS 临时目录用 `/private/tmp`。

需要连依赖准备也离线时，先备好 Python 3.12 和匹配本机的公开依赖缓存，再运行 `LONEWOLF_TRY_OFFLINE=1 ./scripts/try.sh`。可用 `UV_CACHE_DIR` 和 `npm_config_cache` 指向两个独立的外部物理缓存目录。

手动复现请看 [M1a 阅读](./docs/M1A_OFFLINE.md)、[M1b 行情](./docs/M1B_OFFLINE.md)、[M2 工作台](./docs/M2_OFFLINE.md) 和 [M3 诊断](./docs/M3_OFFLINE.md)。

需要手动接入时，请另建独立数据目录，参考 [Batch 1 标准模型](./docs/LIVE_BATCH1.md)、[Batch 2 行情、排雷和公告](./docs/LIVE_BATCH2.md) 与 [Batch 3 星球和本地富化](./docs/LIVE_BATCH3.md)。三批接入均只做了离线协议验收。

## 项目定位

面向个人投资者的**本地优先（Local-First）A 股波段事件驱动分析、筛选与复盘进化工作台**：

- **核心周期**：1~4 周波段事件驱动（盘后并行批处理 + 次日盘前轻量补扫）；
- **第一目标**：先省去每天 50%+ 的海量研报/消息阅读时间、同时不漏重要硬催化与持仓反证；
- **脑手分离**：国产标准大模型负责非结构化事件抽取与强制反证，本地 DuckDB + 确定性规则负责全市场技术指标、排雷与双组实证；
- **特色指标**：内置 `MA888` 五态状态机（含单日点刹与长期贴线蓄势催化突破），并从第一天起 0 成本并行运行关闭 `MA888` 的 B 组对照组；
- **自进化护栏**：L1 信源权重校准 + L2 复盘归因 Playbook + L3 YAML 参数样本外微调，全部经反妄想门控与**人工一键审批**生效并支持版本回滚。

## 设计文档导航

| 文档 | 说明 |
| :--- | :--- |
| [docs/DESIGN_SPEC.md](./docs/DESIGN_SPEC.md) | 总体产品与架构设计方案书（**v2.0 定稿**） |
| [docs/ZSXQ_INGESTION_SPEC.md](./docs/ZSXQ_INGESTION_SPEC.md) | 知识星球信息源实地勘测与采集解析方案（**v2.0 定稿**） |
| [docs/MARKET_DATA_SPEC.md](./docs/MARKET_DATA_SPEC.md) | 同花顺 `Financial-API` (`marketdb`) + `a-stock-data` + `MA888` 本地数仓方案（**v2.0 定稿**） |
| [docs/DESIGN_REVIEW.md](./docs/DESIGN_REVIEW.md) | 第三方独立设计评审原始留档 |

## 配置基线

- [config/rules.yaml](./config/rules.yaml)：默认模板，运行时优先使用数据根内的 `rules/active.yaml` （四层漏斗、`MA888` 五态、信源权重与进化护栏）
- [config/.env.example](./config/.env.example)：环境变量模板（实际密钥、DuckDB/SQLite 运行库与私域记忆存放于本机非网盘同步目录 `~/.local/share/lonewolf/`）

## 交付路线图

1. **M1a — 阅读降噪与证据溯源验证**：知识星球增量同步 / 本地手动 `inbox/` + 关注/持仓公告 + 单次强推理精研反证 + 缺口明示 + 本人单聊简报与可点击本地报告
2. **M1b — 行情底座与 `MA888` 双组对照**：同花顺 `marketdb` 10 年日 K + 东财按日批量排雷缓存 + 精简四层漏斗 + A/B 组并行落库与收盘/次日开盘分列结算
3. **M2 — 本地 Web 工作台与持仓体检**：FastAPI + React 面板、K 线与 `MA888` 非对称关注带标注、持仓四项盘后体检
4. **M3 — 三层进化审批与 MCP**：只读诊断面板 → 样本达标后开放 L1/L2/L3 提案、人工一键审批回滚与权限隔离 FastMCP

## 免责声明与合规边界

- 本项目仅作为个人本地投研辅助、信息整理与复盘学习工具，**不包含任何自动实盘下单功能**，不构成任何投资建议；
- 所有运行数据、密钥与订阅内容严格保存在本机非同步目录，绝不提交至代码仓库或二次分发。
