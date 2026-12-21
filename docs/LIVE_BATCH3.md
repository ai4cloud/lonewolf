# Batch 3 · 手动接入已获授权的知识星球

本批只做离线协议验收。请分别核实自动采集、群组与附件读取、内容留存、有道访问、模型处理权限。登录成功只说明探测时可访问。权限不明时使用本地 `inbox/`。不发通知、不转发、不定时运行、不交易。

## 1. 隔离目录与安装

按 [Batch 1](LIVE_BATCH1.md#一次配置) 准备 Python 3.12 和命令行环境。为星球单独建一个个人专属、非同步的数据根，不复用演示数据。每次打开终端重新导出数据根，并确认 `lonewolf` 在 PATH 内。在仓库根执行以下命令，保留已有配置。

```sh
export LONEWOLF_DATA_DIR="$HOME/.local/share/lonewolf-zsxq"
umask 077
mkdir -p "$LONEWOLF_DATA_DIR/inbox"
cp -n config/.env.example "$LONEWOLF_DATA_DIR/.env"
chmod 600 "$LONEWOLF_DATA_DIR/.env"
```

仅编辑该数据根内的 `.env`。保留 `LONEWOLF_OFFLINE=true`、`LONEWOLF_MOCK=true`、`NOTIFIER_CHANNEL=none`、`ANNOUNCEMENT_FETCH_ENABLED=false` 和 `ZSXQ_ENABLED=false`。使用已安装、可信的 OpenCLI 和官方 Browser Bridge。默认 `OPENCLI_BIN=opencli` 从 PATH 查找。若入口是符号链接，先自行核实其真实目标，再将 `OPENCLI_BIN` 设为真实可执行文件的物理绝对路径。拒绝软链、硬链、共享可写的程序、Git 目录与已知同步区。不要在配置中填写命令参数、口令、Cookie 或浏览器路径。

```sh
lonewolf setup-zsxq
```

此命令检查版本，若目录缺失则执行一次 `opencli adapter eject zsxq`。在 `~/.opencli/clis/zsxq/` 补入仓库的 `sync.js`、`file-url.js` 并绑定宿主注册表。已有同内容文件保持原样，定制或路径异常时停止。只在此步骤安装扩展，不修改 node_modules。更新前请自行保留原有定制。回滚时关闭星球开关，只移走本次新增的两个文件，不删除整个目录。OpenCLI 自身的状态与浏览器登录仍由用户管理。

如已安装旧版扩展，先核对并将这两个旧文件备份到扩展目录之外，再运行安装命令。用同一套 OpenCLI 离线检查命令注册，无需打开 Chrome。

```sh
CI=1 opencli validate zsxq/sync
CI=1 opencli validate zsxq/file-url
```

每条都应退出 0，显示 `PASS`、`Checked 1 command(s)`、零错误和零警告，且没有模块加载失败提示。OpenCLI 1.8.6 找不到目标时也可能显示 `PASS` 和 `Checked 0 command(s)`，此时请停止并核对安装。两个命令均声明 `access: "read"`。首轮省略 `--cursor`，翻页时该选项必须带时间值。

## 2. 本地核对与诊断

自行打开 Chrome，核实所用账号、目标星球的授权范围、登录状态与 Browser Bridge 连接。LoneWolf 不读 Chrome 文件，不尝试自动登录或规避限流。

将数据根 `.env` 中的 `ZSXQ_ENABLED` 改成 `true`。将 `ZSXQ_GROUP_IDS` 填为一个或多个 ASCII 数字编号，英文逗号分隔，不加空格。留空时兼容旧单值 `ZSXQ_GROUP_ID`。编号按字符串处理，重复项去重。设置 `ZSXQ_MAX_PAGES_PER_RUN` 为 1 到 15 的整数。

```sh
lonewolf doctor --check-zsxq --static-only
lonewolf doctor --check-zsxq
```

第一条只检查配置、本机扩展内容及版本。第二条还会通过桥接读取**首组第一页**，消耗一次访问，不落业务批次、帖子、水位或附件，不回显内容。退出码 0 表示相应检查通过，1 表示只读探测失败，2 表示参数、配置或安装问题。掉线请在本机处理，遇限流立即停止。关闭星球后才能单独检查或运行其他 live 模式。普通 `lonewolf run` 不读取真实配置文件，不启动 OpenCLI。

## 3. 小流量试跑与补拉

```sh
lonewolf run --live-zsxq --max-pages 1
```

**这是一次正式写入**。上限只限制全组共用的星球主题页数，不能放宽配置。即使一页也可能请求有道、下载图片和附件、读取整个本地 inbox。关闭模型时本地模拟阅读。会在数据根写入 `workbench.sqlite` 的批次、水位、脱敏正文、解析证据和事件，生成 `reports/` 的 HTML、TXT，缓存原图及产业链资料。请妥善保护整个目录。

- 首次最多回看三天，跳过置顶判断游标，翻页及跨组间隔随机 2.5 到 5 秒。按最久未尝试的组先拉，单组连续补页，全组最多 15 页。每组分别保存断点，缺页不推进。回溯到旧水位前五分钟后才推进到本轮起点。冷启动空页沿用离线同步器的完成语义。
- 遇页限、限流、失效、超时或游标卡住，检查简报首行及④栏，组号按配置顺序显示。等待权限恢复和平台允许后再手动补拉。命令成功只表示批次已封存。相同上海日期、场次、版本复用旧报告。如需同日继续，用相同开关并加 `--version 2`，后续递增。续拉优先补断点，补齐之后再开新批抓取新增部分。
- 星球与本地文件同时摄取。星球五标签沿用[采集规范](ZSXQ_INGESTION_SPEC.md)。仅展开严格匹配的有道分享链接。其他链接、空正文、未解析完的附件和低密度图片在④栏待核。忽略 MP3。PDF、XLSX 先索引，有硬催化、反向线索、明确附图提示或无正文时按需读取。DOCX 只索引。
- 图片当天缓存为 `cache/<标识摘要>.image`，后续运行清理满 30 天的原图，保留解析文本和版本。可在命令行所在的隔离 Python 环境自行安装带本地模型的 `rapidocr_onnxruntime`。缺少引擎或无法识别时保持待核。没有后台清理任务。

## 4. 授权联合模式

先按 [Batch 1](LIVE_BATCH1.md) 配置标准模型密钥和预算，按 [Batch 2](LIVE_BATCH2.md) 配置行情。星球与模型合用时，已授权的星球正文、文件名、有道、OCR、附件解析文字和本地收件箱会经自动脱敏后外送，可能收费。脱敏可能遗漏敏感内容。行情及公告可能暴露关注标的。只使用已获相应授权的组和材料。可选择以下一种组合，在独立数据目录或新版本中执行。

```sh
lonewolf run --live-zsxq --live-llm
lonewolf run --live-zsxq --live-market
lonewolf doctor --check-zsxq --check-market --check-llm
lonewolf run --live-zsxq --live-market --live-llm
```

三项联合诊断包含真实探测和计费请求。行情盘后按上海时间 17:30 起运行。只有含行情授权的组合可按需开启公告。已封存批次不会因切换开关重新计算。通过 [本机工作台](LIVE_BATCH1.md#本机工作台) 或 `/api/runs` 查看结果。

默认 `ZSXQ_VISION_ENABLED=false`，即使开启文本模型也不发送图片。只有逐张人工检查图片内容、附带元数据及外送许可后，才能把对应缓存文件的**内容** SHA256 小写十六进制值填入 `ZSXQ_VISION_SHA256`（英文逗号分隔，不能用文件名摘要），并开启视觉。须同时启用星球和模型，将快筛设为 DeepSeek 标准端点及 `deepseek-flash`。再次拉到未读图片时，只有低密度或复杂表格提示、OCR 未检出敏感行且内容摘要完全匹配的 PNG/JPEG 才可能以原图外送，共用预算。原图无法保证自动脱敏，权限不确定时保持关闭。不会为重读历史图片自动扩展采集范围。

## 协议假设与未核事项

- 已在隔离的临时 HOME 中用 OpenCLI 1.8.6 离线验证两个扩展的加载与注册，业务调用仅用假进程和模拟响应。假设浏览器在已登录的 wx.zsxq.com 环境对 api.zsxq.com 执行带会话的只读 GET，`resp_data.topics`、带时区的时间戳、`talk` 与 `resp_data.download_url` 符合规范。JS 在解析前将 ID 转成字符串。
- 有道只读 share.note.youdao.com 下的受支持路径，例如 `/s/<id>` 和 `/web/#/note/<id>`，按 `sev=j1` 读取，间隔 0.5 到 1 秒。普通失败后仅从校验通过的链接提取编号，重建 `https://share.note.youdao.com/ynoteshare/index.html?id=<id>&type=note` 交给 `opencli youdao note`，不转发原链接的参数或片段。非法链接不降级。支持单元素数组中的 `title` 和 `content`，标题优先取非空 `tl`，其次取 `title`。双失败或正文为空仍标待核。
- 不跟随 HTTP 重定向。图片限 image.zsxq.com、images.zsxq.com，文件限 file.zsxq.com、files.zsxq.com。要求 HTTPS、公网解析并固定连接地址，独立客户端禁代理和跳转。笔记、图片、文件分别最多 2、10、32 MB。实际域名不符时先人工核实，不自动扩大范围。
- 未验证真实 Chrome、OpenCLI 业务命令、网页接口、CDN、OCR 引擎、模型视觉能力、计费、行情或实际阅读效果。解析失败可使用获准的本地手工导入通道。
