# Batch 2 · 手动接入行情、排雷与公告

普通 `lonewolf run` 和快速试用仍为离线模拟。只有下列带接入开关的命令会外联。开发验收仅使用合成数据和 MockTransport，没有验证线上权限、实际可用性、耗时或收益。请先阅读文末的协议限制。

## 本机准备

使用个人专用的非同步目录，与模拟演示、其他接入模式分开。使用 Python 3.12、uv 和已备好的离线依赖。在仓库根执行下列命令。已有配置不覆盖。

```sh
export LONEWOLF_DATA_DIR="$HOME/.local/share/lonewolf-live"
export UV_PROJECT_ENVIRONMENT="$(mktemp -d)/venv"
uv sync --locked --offline
export PATH="$UV_PROJECT_ENVIRONMENT/bin:$PATH"
umask 077
mkdir -p "$LONEWOLF_DATA_DIR/inbox"
cp -n config/.env.example "$LONEWOLF_DATA_DIR/.env"
chmod 600 "$LONEWOLF_DATA_DIR/.env"
```

每次打开终端都要显式指定数据根，且能找到已安装的 lonewolf。可以在 HOME 下运行，数据根须在 HOME 的 `.local/share/` 内另建子目录。其他工作目录下请指定目录外的独立路径。禁止在 Git 树、SynologyDrive 或符号链接下放置数据，禁止将数据根设为 HOME。

只编辑数据目录内的 `.env`，不向 shell 传入 Key，不使用引号、行尾注释或重复键。保留离线和模拟保护为 true，星球为 false，通知为 none。模板中的数据根不能替代显式环境变量。

- 在 [同花顺管理页](https://fuyao.aicubes.cn/admin/) 申请 Key，替换 `HITHINK_FINANCE_API_KEY`。仅明确授权备灾时填写不同的 `HITHINK_FINANCE_BACKUP_API_KEY`。
- `HITHINK_FINANCE_DOWNLOAD_HOST` 留空仅允许精确主机 fuyao.aicubes.cn。公开协议未列出固定的 S3 下载主机。如供应商使用其他主机，须先独立核实，再填写单个完整主机名。不要复制签名链接、填通配符或从异常中自动放行。下载使用独立 HTTPS 请求，不带 Key，不跟随跳转。
- `ANNOUNCEMENT_FETCH_ENABLED=false` 为默认值。开启后会向同花顺逐股发送去重后的持仓股、关注股、当批候选及近三日正事件的代码。代码集合可能反映个人偏好。仅在同意时设为 true。当前不接巨潮、星球、有道、OCR、通知、交易或定时任务。
- 行情单开使用本地模拟阅读，可保留模型占位符。联合模式按 [Batch 1](LIVE_BATCH1.md) 填写标准模型和预算。只有授权外送的材料才应放入 inbox，文件名和正文都会参与处理。自动脱敏可能遗漏私人内容。

## 检查和运行

```sh
lonewolf doctor
lonewolf doctor --check-market
lonewolf run --live-market
lonewolf run --live-market --session morning
lonewolf run --live-market --version 2
```

静态 doctor 不联网。填了行情主 Key 时检查行情配置，另有实际模型 Key 时一并检查。否则沿用 Batch 1 检查。行情探测仅 GET 一次涨停统计，不下载行情、不查询持仓、不触发模型。退出码 0 表示相应检查通过，1 表示探测失败，2 表示本地配置或执行错误。探测成功仍须检查实际批次的行情和排雷覆盖。

如需联合模式，改用以下命令。探测模型会发送固定小请求，模型调用可能收费。单开 `--live-llm` 或单独 `--check-llm` 时公告必须关闭，不请求任何行情与东财数据。

```sh
lonewolf doctor --check-market --check-llm
lonewolf run --live-market --live-llm
lonewolf run --live-market --live-llm --session morning
lonewolf run --live-market --live-llm --version 2
```

- 以上海时间为准。盘后 17:30 起手动运行。盘前 08:30 起仅补查增量，不替换行情，错过开盘会标记。请自行按交易日运行。
- 同一天、同场次、同版本直接复用已封存批次。接入使用独立于模拟批次的数据根。若首次收盘数据未就绪，查看事件摘要，等数据就绪后用同样开关加 `--version 2`。同日同规则下沿用尚未筛选的精研结果。更晚修订请继续递增版本。
- 检查 `reports/` 中的 HTML 和 TXT。持仓反证在首栏，风险不全保留提醒并标记 UNKNOWN_PENDING，禁止入选。行情日期、校验、候选覆盖或温度计不合格时保留上版行情，暂停精选与结算。批次封存成功不代表数据已齐。用 [Batch 1 工作台步骤](LIVE_BATCH1.md#本机工作台) 准备前端并运行 `lonewolf web`，可从 `/api/runs` 查看批次。
- 2004 直接拒绝，不重试或切换。4001 仅按 rate_limited 做有限指数退避。daily_limited 当天停用主 Key，仅在已配置时串行改用备源。请勿删除当日 cache 内的限额标记或清空业务账本。限额状态仅在同一数据根共享。

## 协议依据和待核范围

1. 根据同花顺的 [REST 契约](https://github.com/Hithink-Tech-Org/Financial-API/blob/main/docs/api/README.md)、[全市场导出](https://github.com/Hithink-Tech-Org/Financial-API/blob/main/docs/api/market-dumps.md)、[指数](https://github.com/Hithink-Tech-Org/Financial-API/blob/main/docs/api/index/a-share-index.md)、[封板统计](https://github.com/Hithink-Tech-Org/Financial-API/blob/main/docs/api/a-share/special-data-limit-up-statistics.md) 和 [涨跌停池](https://github.com/Hithink-Tech-Org/Financial-API/blob/main/docs/api/a-share/limit-up-data.md) 实现。首次使用 daily-k，距上版不超过 7 个自然日时合并 daily-k-10d，并使用当日 adjustment-factors。校验本地列、日期、价格、重复、因子和候选覆盖，遇到上游明确 validate=false 直接拒绝。官方 CLI 的全部校验仍待比对。
2. 下载按原始字节流写入暂存文件，要求文件头为 PAR1、完整长度不超过 2 GiB，且下载字节数等于 Content-Length。传输中断后从已写入偏移续传，逐次校验 206、Content-Range、分段长度及可用的强 ETag。最多发 5 次下载请求，默认退避 1、2、4、8 秒。403 最多重新申请一次签名，再做主机校验。续传无强 ETag 时要求换签后仍指向同一对象路径。若源站未声明支持 Range，已有部分数据时最多从头重试一次。错误范围、非 206 的续传响应和超限响应直接拒绝。
3. daily-k、daily-k-10d 和 adjustment-factors 各自通过传输校验后立即按上海运行日和种类写入 cache/，再下载下一份或处理行情。缓存经暂存文件原子替换，最后发布清单。清单只含日期、种类、长度和 SHA-256。读回逐份校验清单和文件，要求单链接的普通文件且大小、摘要匹配。签名和地址只用于当前请求。同日后续版本复用有效文件，从全量转增量时首次获取 daily-k-10d。日 K 无法读取、内容校验失败、交易日陈旧或缺候选标的时失效对应的日 K 缓存。复权文件无法读取、公司行动非法或因子校验失败时失效对应的 adjustment-factors 缓存。统计、指数或发布等下游故障保留已完成文件。上版行情库继续提供读取。
4. 日 K 以股、元和上海零点毫秒为输入。日 K 与除权日期使用系统 Asia/Shanghai 历史日历校验，包括 1986–1991 年的夏令时。公司行动逐条校验日期、代码和四项数值。现金、配股比例和配股价须非负，送股比例大于 −1，允许合法缩股。按股票、除权日和四项数值去除完全重复的记录，再按股票和除权日汇总现金、送股、配股比例以及逐笔配股比例 × 配股价。除权参考价为（除权前有效收盘 − 总现金 + 配股款合计）÷（1 + 总送股比例 + 总配股比例）。汇总数值须有限，公式分子、分母及单次和累乘因子须为有限正数。用除权前收盘与参考价之比累乘，末日归一。
   - DuckDB 校验按阶段返回固定原因码。 `incoming_invalid` 表示日 K 读取、校验或增量衔接失败，也用于识别陈旧或不足的日 K。`actions_invalid` 表示复权文件读取或原始公司行动校验失败。`factors_invalid` 表示合并公司行动或计算因子失败。未知故障仅显示通用离线读写提示，保留缓存。原因码和提示省略底层异常及输入数据。
   - 只在当日完整涨停池内且最高最低同价时标记一字涨停。例如 36 个池代码全部参与判断。温度计和涨跌停比使用封板统计 STATS 的官方涨停家数，例如 31。池总数低于官方数时整批行情待核。成交额和 20 日均额来自日 K 汇总，按十亿元送温度计。基准取近一年沪深 300。供应商缺值约定、真实整包容量与成分完整性、休市日历、历史复权一致性及跨库断电恢复仍待验证。
5. 东财参考 [a-stock-data 公开字段说明](https://github.com/simonlin1212/a-stock-data/blob/main/SKILL.md) 的解禁、预告与停复牌部分。四张表各一页时仍为四次串行 GET，间隔至少 1.2 秒。适配层每批最多 28 次，按首屏实际容量校验 count、pages 和后续各页行数，拒绝重复页和不完整批次。离线样本的预告 82、解禁 165、停复牌 11、估值 5583 行，在单页最多 500 行时合计 15 次请求。RPT_LIFT_STAGE 查当日至第 30 天，FREE_RATIO 按小数转百分比，按原规则仅累计次日起的逐笔解禁。RPT_CUSTOM_SUSPEND_DATA_INTERFACE 按当日查停牌区间，前一自然日结束的记录标记复牌。完整稀疏表中的无记录可解释为无解禁或无当日停牌。
6. 当日 RPT_VALUEANALYSIS_DET 简称用于股票名单和 ST 检查。RPT_PUBLIC_OP_NEWPREDICT 是稀疏事件表，以本自然季度末为当期，取截至当日已公告的预告类型。两表确认完整后，名单内缺席预告的股票记为「无当期预告」，预告表完整且为空也适用。三表模式仅用预告自带简称判断明确出现的股票。名单或预告残缺、日期不符或超过请求上限时，相应风险保持 UNKNOWN_PENDING。完整风险批次按日复用，旧版当日缓存首次使用时重新采集。供应商当日估值名单覆盖、公告延迟和停复牌边界仍待实盘核对。
7. [同花顺公告列表](https://github.com/Hithink-Tech-Org/Financial-API/blob/main/docs/api/news/news-notice.md) 使用 thscode 和原样游标，最多五页，未查完提示缺口。日期按当天零点归档，实际首次观测以抓取批次时间为准。列表仅记标题，金额与期间保持待核。
