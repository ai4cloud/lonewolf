# 知识星球信息源采集与解析方案（v2.0 定稿）

> 定稿日期：2026-12-20  
> 关联主方案：[DESIGN_SPEC.md](./DESIGN_SPEC.md)  
> 适用说明：本文档基于对已订阅投研类星球的实地接口勘测与第三方设计评审收敛而成；具体 `group_id` 全部通过本机非同步 `.env`（`ZSXQ_GROUP_ID`）配置，代码与仓库中不硬编码个人订阅 ID 或原始私域文本。

---

## 一、实地勘测结论与已修复的边界问题

### 1. 接口连通性、翻页与权限边界
- **合规与授权前置**：部署启用自动采集前，先对照知识星球平台协议及目标星主权限设定确认适用边界；同时**永久保留本地 `inbox/` 手动导入通道**（支持 PDF / MD / TXT / XLSX），确保在任何权限或登录受限场景下工作台均可照常运转。
- **翻页机制已验证**：
  - 首页：`GET /v2/groups/{group_id}/topics?scope=all&count=20`（单页上限 20 条）；
  - 翻页：取本页最后一条的 `create_time` URL 编码后拼入 `&end_time=<encoded>`，实测返回 HTTP 200 无缝翻页；
  - 工作日高峰预估 60~150 条/日，每日增量通常 3~8 页。
- **已修复的 2 个高危工程 Bug**：
  1. **17 位长整型 ID 精度丢失**：实测星球 `topic_id` 为 17 位整数，超出 JavaScript `Number.MAX_SAFE_INTEGER`（16 位），原生 `JSON.parse()` 会把相邻 ID 静默合并导致漏采。**强制规范**：`opencli` 同步脚本在 `JSON.parse` 前先用正则把大整数 ID 转成字符串，全链路（JS / Python / SQLite）`topic_id`、`file_id`、`image_id` 一律使用 `TEXT` 字符串存储。
  2. **旧置顶帖 / 中途失败导致永久漏采**：不能“遇到任意已存在 `topic_id` 就立即停止”。**强制规范**：跳过 `sticky=true` 帖不作为停止条件；分别维护“上次连续覆盖高水位（`continuous_watermark_time`）”与“本轮分页游标”；**只有整轮连续回溯触达高水位（加 5 分钟重叠缓冲，按 `topic_id` 幂等去重）才推进高水位**；遇 15 页上限、限流或掉登录立刻停止，标 `PARTIAL` 并在简报顶部明示缺口，下一轮优先补齐。

### 2. 星球原生 5 大标签路由（零成本可信度分级）

| 标签 | 作用与系统处理策略 |
| :--- | :--- |
| **`#出处未知#`** | 默认标为 `UNVERIFIED_SOURCE`，必须与官方公告/财报或其他正规卖方交叉核验后才允许进精选 |
| **`#笔记链接#`** | 直通有道云笔记纯 HTTP 提取通道（含高频价格周报与深度电话会议纪要） |
| **`#周观点#`** | 行业景气与宏观/股债复盘语料，同步提供给 Layer 1 背景展示 |
| **`#小作文汇总#`** | 默认标为 `RUMOR_ONLY`，**严禁**作为业绩/订单硬催化入精选或凭加分升级 |
| **`#产业链图谱#`** | 沉淀至本机非同步目录 `memory/supply_chains/`，用于催化标的映射检索（绝不入共享 Git） |

### 3. 四类真实内容形态与按需富化策略
实测转发搬运类星球的 `owner.name` 统一为星主本人，真实信息源为正文/标题中的**卖方券商与分析师团队署名**（如 `天风医药杨松团队`、`东吴电新`、`浙商新兴产业`）；署名无法确认时标 `UNKNOWN_TEAM`，绝不强行归因。

| 内容形态 | 确定性富化方案（Stage 0） | 失败/未读兜底（防静默丢漏） |
| :--- | :--- | :--- |
| **A. 纯文本长点评/纪要（~80%）** | 解码 `<e type="web">` / `<e type="hashtag">`、提取券商/团队署名与内容指纹 | 文本中若显式提及“详见附图/如下表”且存在附件，不因正文长而跳过附件检查 |
| **B. 有道云笔记外链（`#笔记链接#`）** | 支持 1 帖多链；纯 HTTP GET `https://share.note.youdao.com/yws/public/note/{note_id}?sev=j1`（带 `Referer`），0.2~1 秒直取完整正文与标题 `tl`；解析异常降级 `opencli youdao note` | 外链拉取失败或内容为空时，写入 `PENDING_REVIEW` 并在简报“待核项”明示，绝不静默判噪音 |
| **C. 短文本 + 高清长图截图（~10%）** | 图片 URL 带过期签名，**同步当天立刻下载至本机非同步缓存目录**；先走 **macOS 原生 Vision OCR / RapidOCR 零成本提取文字**；仅当 OCR 密度低或属于核心复杂表格时，按需调用支持视觉的 **`deepseek-flash`** | 缓存原图 30 天自动清理，但**提取的证据文本片段、摘要与解析版本号永久留库**，区分“历史回放”与“重解析” |
| **D. 文件附件（`talk.files`）** | **严格忽略系统自动生成的 `.mp3` 朗读语音**；对 `.pdf / .xlsx / .docx` 先读文件名、首页/表头索引元数据，命中硬催化或纯附件零正文帖按需通过 `/v2/files/{file_id}/download_url` 低频下载并用 `pymupdf` / `openpyxl` 提取 | 纯附件未解析完之前标 `PENDING_REVIEW` 显式展示，绝不因初筛低于 70 永久跳过 |

### 4. `opencli zsxq` 扩展机制
使用官方 `opencli adapter eject zsxq` 在本机 `~/.opencli/clis/zsxq/` 新增 `sync.js` 与 `file-url.js`（源码纳入仓库 `backend/adapters/opencli_zsxq/` 管理），零修改 `node_modules`、完全复用 Chrome 现有登录会话。

---

## 二、采集、富化与两级解析流水线

```mermaid
flowchart TB
    A["17:30 触发: 读取 continuous_watermark (并扫描本地 inbox/)"] --> B["opencli zsxq sync: 跳过 sticky / 无损字符串ID / 页间随机2.5~5s / 上限15页"]
    B --> C{"是否连续触达高水位?"}
    C -- 是 --> D["推进 continuous_watermark (状态 OK)"]
    C -- 否(限流/掉登录/超页) --> E["保留旧水位 + 记录缺口 (状态 PARTIAL，简报明示)"]
    D & E --> F["Stage 0 四通道富化: 有道 sev=j1 / 当日长图缓存+本机OCR / 非MP3文件索引 / 标签分级"]
    F --> G["Stage 1 全量初筛 (DeepSeek-Flash): 识别4类硬催化 + 反向反证(取消/撤回/下修) + 抽取标的与券商团队"]
    G --> H["轻量聚类: 3日窗内按 [标的+催化类型+项目/产品词] 聚合, 反向词单列 NEGATIVE_UPDATE"]
    H --> I["Stage 2 Top 10~15 单次精研与强制反证 (DeepSeek-V4-Pro): 联动财报/公告分列事实与假设 -> 输出《硬催化事件卡片》"]
```

---

## 三、SQLite 核心表结构（存放于 `$LONEWOLF_DATA_DIR/workbench.sqlite`）

所有 ID 字段均采用 `TEXT` 类型，确保 17 位长整型无损与幂等重跑：

1. **`zsxq_sync_checkpoints`**：`group_id (PK)`, `continuous_watermark_time`, `last_run_at`, `last_run_status (OK / PARTIAL / AUTH_EXPIRED / RATE_LIMITED)`, `pages_fetched`, `new_topics_count`, `gap_note`。
2. **`zsxq_raw_topics`**：`topic_id (PK TEXT)`, `group_id`, `source_channel (zsxq / manual_inbox)`, `create_time`, `first_seen_at`, `content_version`, `sticky`, `raw_text`, `clean_text`, `content_hash`, `hashtags_json`, `credibility_tag (NORMAL / UNVERIFIED_SOURCE / RUMOR_ONLY / SUPPLY_CHAIN_REF)`, `broker_org`, `analyst_team`, `enrichment_status (PENDING / DONE / PARTIAL / FAILED)`, `screen_status (PENDING / DONE / SKIPPED)`, `raw_payload_json`。
3. **`zsxq_external_notes`**：`id (PK)`, `topic_id (FK TEXT)`, `provider (youdao / other_web)`, `note_id (TEXT)`, `source_url`, `note_title`, `extracted_text`, `fetch_method (http_sev_j1 / opencli_browser)`, `fetch_status (DONE / FAILED)`, `fetched_at`。
4. **`zsxq_attachments`**：`attachment_id (PK TEXT)`, `topic_id (FK TEXT)`, `kind (image / pdf / xlsx / docx)`, `file_name`, `file_size`, `local_cache_path`, `parsed_text`, `parse_method (apple_vision_ocr / rapidocr / deepseek_flash_vision / pymupdf / openpyxl / skipped)`, `parse_version`, `parse_status (PENDING / DONE / FAILED)`。
5. **`extracted_events`**：`event_id (PK TEXT)`, `cluster_key`, `event_direction (POSITIVE / NEGATIVE_UPDATE)`, `category`, `tickers_json`, `fact_summary`, `inferred_impact_and_assumptions`, `verification_level (VERIFIED_FILING / CROSS_VERIFIED / UNVERIFIED / PENDING)`, `pending_fields_json`, `independent_source_count`, `topic_ids_json`（**允许为空**，支持由公告独立发现的持仓反证！）, `source_keys_json`, `created_at`。
6. **`zsxq_source_profiles`**：`source_key (PK，格式 broker_org::analyst_team)`, `total_topics`, `hard_catalyst_hits`, `verified_filing_rate`, `settled_samples_n`, `win_rate_t10`, `avg_alpha_t10`, `win_rate_t20`, `avg_alpha_t20`（**注**：仅作客观统计展示与 L1 提案依据，生效权重以 `config/rules.yaml` 为唯一真相源）。

---

## 四、限流、容灾与隐私红线

- **礼貌低频**：页间随机休眠 `2.5 ~ 5.0` 秒，单次硬上限 `15` 页；首次冷启动仅回溯最近 `3` 天建基线；有道纯 HTTP 间隔 `0.5 ~ 1.0` 秒；遇 `429` / `1059` / 掉登录立刻中止并推本人单聊提醒，绝不死循环重试。
- **Prompt 注入隔离**：星球帖子、外链与附件文本均按不可信资料块传入模型，仅允许输出结构化 JSON，禁止驱动任何系统写操作或外发动作。
- **隐私隔离**：发给国内标准模型 API 的请求自动剥离账号凭据、带签名图片链接与个人持仓细节；所有原始文本与缓存保存在本机非同步 `LONEWOLF_DATA_DIR`，日志不落原文；原图 30 天自动清理，仅保留结构化文本证据。
