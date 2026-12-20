# M3 离线诊断、审批与只读 MCP

所有示例和测试均为合成数据。只在受信任的单用户本机使用。没有接入真实行情、订阅、模型、推送、账户或交易。诊断指标用于检查软件行为，不验证投资效果。

## 从锁文件离线重建

在仓库根目录使用 Python 3.12、uv、Node 22、npm 10。预先将 `UV_CACHE_DIR` 和 `npm_config_cache` 指向与目标平台匹配、在仓库及同步区外的完整公开依赖缓存。缓存缺包时仅在独立的开发构建阶段从官方 PyPI 和 npm 预取，再用下列命令复建。M3 使用官方 Python SDK mcp 1.30.0，前端未引入新包。

```sh
: "${UV_CACHE_DIR:?需要隔离的 uv 缓存}" "${npm_config_cache:?需要隔离的 npm 缓存}"
export T="$(mktemp -d)"
export T="$(cd "$T" && pwd -P)"
export TMPDIR="$T" PYTHONDONTWRITEBYTECODE=1 UV_OFFLINE=true UV_NO_CONFIG=true
export UV_PROJECT_ENVIRONMENT="$T/venv" RUFF_CACHE_DIR="$T/ruff"
export LONEWOLF_DATA_DIR="$T/data" LONEWOLF_DUCKDB_PYTHON="$T/venv/bin/python"
export LONEWOLF_OFFLINE=true LONEWOLF_MOCK=true ZSXQ_ENABLED=false ANNOUNCEMENT_FETCH_ENABLED=false NOTIFIER_CHANNEL=none
export npm_config_offline=true npm_config_userconfig=/dev/null npm_config_audit=false npm_config_fund=false
export npm_config_logs_dir="$T/logs" npm_config_update_notifier=false
uv lock --check --offline
uv sync --locked --offline
uv pip check --python "$T/venv/bin/python"
export PATH="$T/venv/bin:$PATH"
cp -R frontend "$T/ui"
(cd "$T/ui" && npm ci --offline --ignore-scripts)
```

验收在禁止网络的系统沙箱中运行。再给这个新建的虚拟环境和 Node 子进程安装进程级禁网钩子。Python 测试另有自动 socket 拦截，DuckDB 子进程自行禁网，jsdom 使用模拟 fetch。以下命令只适用于新建的临时环境。

```sh
printf '%s\n' 'import sys' 'def deny(event,args):' '    if event in ("socket.connect","socket.getaddrinfo","socket.sendto","socket.sendmsg","socket.bind"):' '        raise RuntimeError("offline")' 'sys.addaudithook(deny)' > "$T/venv/lib/python3.12/site-packages/sitecustomize.py"
printf '%s\n' 'function block(){throw Error("offline")}' 'require("node:net").Socket.prototype.connect=block' 'require("node:dgram").Socket.prototype.send=block' 'require("node:dns").lookup=block' 'globalThis.fetch=block' > "$T/offline.cjs"
export NODE_OPTIONS="--require=$T/offline.cjs"
pytest -q
node --test tests/opencli.test.mjs
ruff check backend tests
ruff format --check backend tests
(cd "$T/ui" && npm run typecheck && npm run lint && npm test && npm run build && node verify.mjs)
git diff --check
```

## 诊断及人工操作

先用全新空数据根生成 30 组带正反例、反馈和冻结候选的合成记录。此夹具用于提案验收。要演示 K 线，可在另一个新目录运行 M2 的 `lonewolf m1b-demo`，样本不足时只能诊断。

```sh
test ! -e "$LONEWOLF_DATA_DIR" && PYTHONPATH=tests python -c 'from test_m3 import seed; from backend.store import Data; seed(Data())'
lonewolf diagnose
lonewolf propose L1 --source '模拟证券::合成团队'
lonewolf propose L2
lonewolf propose L3
```

每次只生成一张待审批卡或返回缺口。逐张核对基线、YAML 差异、证据和影响个股。决定接受后单独执行 `lonewolf approve "$PROPOSAL_ID"`，变量取自所选卡的 proposal_id。审批改变基线，同一旧基线的其余卡须重新生成。例如当前 2.1.2 时，明确决定回退才执行 `lonewolf rollback 2.1.1 --baseline 2.1.2`，产生 2.1.3。两种操作都不会修改已冻结的批次。

Web 部署沿用 [M2 的本地静态资源复制和回环启动](M2_OFFLINE.md)。只在允许本机回环的独立环境启动服务，上述验收环境禁用 bind。进入“进化诊断”查看证据、生成提案、人工批准或按版本回滚。Web 和 CLI 使用同一套服务。API 只允许本机同源请求，写操作要求 JSON，受 Sec-Fetch-Site 和 CSP 保护。提案字段和外部内容由 React 文本节点呈现。

| 请求 | 输入 |
| --- | --- |
| GET /api/evolution | 诊断、待审、条文、版本和 OOS 失败审计 |
| POST /api/evolution/generate | `{"layer":"L1","source":"模拟证券::合成团队"}`，L2、L3 仅传 layer |
| POST /api/evolution/approve | `{"proposal_id":"卡片上的64位摘要"}` |
| POST /api/evolution/rollback | `{"version":"2.1.1","baseline":"2.1.2"}` |

## 证据与边界

- 帖数按署名和 topic_id 去重。正向事件共享 cluster_key、帖子、公告、笔记、附件或去空白正文摘要时归并，取首个有证据的观察。只给最早可归属的已读正常署名记功，同批同时间按帖子编号打破平局。该规则不能识别没有共同标识的改写稿。核实率以关联公告核实或交叉核实事件的帖子计，独立胜率按信号收盘相对沪深 300 超额大于零计，T+10 与 T+20 分列 Wilson 95% 区间。等待或无估值不入调参分母。
- A/B 对照以同一可估值配对机会等权，分别使用各组 T+10 次日开盘超额，未选或未成交计零。已成交减去合成往返成本 10 个基点，此假设不代表真实费率。可成交率保留未成交并排除仍在等待的记录。按 A 组拦截后净超额为正列出错过事件，按收盘路径最大不利变动幅度展示三档分布。
- L1 以独立 T+10 终态为准，至少 15 个。Beta(2,2) 加胜负数，目标权重为后验均值两倍，累计范围 0.5 至 1.5。单次相对变化不超过 15%，六位小数向原权重收敛。传闻乘数始终为零。
- L2 使用同类已结算正反例和事件级 noise 或 missed 反馈生成条文，保守标记“可能原因”。每种情境同时保留一条。获批且生效日不晚于信号日、审批时间不晚于批次截止且审批日不晚于信号日才进入同类精研反证，条文不能充当事实引用。
- L3 一次只尝试将技术门控 max_bias_ma20_pct 相对下调 10%，单位为百分点，范围 5 至 25。用冻结候选重新运行两次 A 组排名。至少 30 个独立可回放样本，至少 5 个信号日。新结算额外冻结 settled_on，旧记录若仅有行情终点 as_of，无从证明实际完成日，保留诊断并排除出 L3 检验。按日期前 60% 作为训练候选，后两段各约 20% 独立验证，每轮只纳入在验证开始前已完成结算的训练事件，前一轮验证集不转入训练。两轮训练与验证的每机会净超额增量均须为正。失败仅记录聚合审计，通过也须手动批准。按上海时间每自然月最多批准一次 L3，显式回滚保留原计数。反复查看同一历史区间仍有过拟合风险。
- 规则变更与批次、备份共用 SQLite 写保留锁。审批按当前基线与证据重新生成整张卡，校验摘要、参数、护栏、MA888 边界和月度次数。只允许固定的提案算法，不接受任意 YAML。规则模板只读，运行时仅缺少 rules/active.yaml 才回退。rules/catalog.json 保存卡片及失败审计，rules/versions/ 保存各版本，active.yaml 同时保存生效内容、获批 Playbook、审批历史和版本 SHA-256 清单。先写快照，最后原子替换 active.yaml。中断留下的未登记快照不参与读取和备份。按冻结 rules_version 调用 `backend.store.rules(version)` 可取原版本。该方案假设可信单用户本地文件系统，不提供恶意篡改认证或断电耐久性保证。

## 备份与只读服务

```sh
lonewolf backup m3_demo
lonewolf restore m3_demo "$T/restored"
LONEWOLF_DATA_DIR="$T/restored" lonewolf diagnose
pytest -q tests/test_m3.py -k 'm308 or m309'
```

备份沿用 M2 的路径、校验和空目标限制，逐文件覆盖规则、版本清单和审批数据。MCP 客户端在同一隔离环境以 `lonewolf mcp` 启动 stdio 服务，无监听端口。只暴露 batches、summary、research、ab_stats、diagnostics、proposals。summary 和 research 仅接受 run_id（32 位小写十六进制），其余工具无参数。SQLite 以 mode=ro、query_only 和 authorizer 读取，DuckDB 短连接只读且禁止外部访问。信源仅返回摘要标识，卡片只返回不可信分类块和计数，工具日志仅含固定工具名与结果。无任意 SQL、路径、原文、持仓或写工具。

分项使用 `pytest -q tests/test_m3.py -k m301`，筛选词依次换为 m302 至 m310。01–04 覆盖统计、阈值、条文时点和滚动验证，05–07 覆盖冲突、冻结回放、规则路径和异目录恢复，08–09 覆盖只读连接与真实 stdio 请求，10 覆盖 API 与 CLI。前端测试包含提案文本渲染和审批、回滚的显式请求。
