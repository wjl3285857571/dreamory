# 变更日志

本项目遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.0.0/) 与
[语义化版本](https://semver.org/lang/zh-CN/)。

## [0.4.8] - 2026-12-29

### 新增

- `setup` 可选接入多个本机助手，默认分端授权。现有安装不自动迁移。`doctor --hosts --runtime` 区分配置、实际入口调用与补录缺口。
- 历史与新消息共用原件、稳定编号、授权与增量版本。支持按日回顾、原话与说话人检索、同一会话短引用、订正、撤回、索引重建和独立恢复。
- 可选择项目决定的目标端，默认保留宿主原生记忆。夜间按增量复盘，复用方法账本，按接收端去重晨报。首次历史复核可估算、限额和续跑。

### 修复

- 缺失日期不再用导入时钟伪造旧事实，跨午夜逐条归档。过期提醒仍可查询未结状态。更正、撤回、渠道收紧、重复导入和中断重试均走受保护版本。

## [0.4.7] - 2026-12-28

本次发布汇集 v0.4.5 至 v0.4.7 的分层记忆改动。受保护读取默认关闭，既有安装不会自动迁移。

### 新增

- 分层副本支持多来源对账、历史前缀核实、容量预演、版本关系和按宿主授权。项目与助手可以引用同一条记录，关联不会自动共享。
- 支持逐条复核、订正、撤回和过期管理。夜间可提名原记事序号，核对重复、冲突和改口。复核来源与授权读取分开处理。
- 增加单宿主读取开关。钩子、MCP 和检索只读核准版本，支持停读和仅保留核准核心的安全回退。受保护的 Codex 可保留原有记事与 Stop 采集入口。
- 候选开场可在预算内补充已核准且有同文依据的近况和待办。新增 `shadow-audit` 本地概览、递送检查和变更影响预览。

### 修复

- 减少相近动作、同名事项、历史和引用导致的检索误取，修正归档更新、降权和到期过滤。
- 旧授权随内容变化失效，撤回后旧会话无法继续读取。夜间更新先停读再复核。
- 支持中断重试，只清理已确认归属且不再使用的工作目录，保留无法确认的材料。

## [0.4.4] - 2026-12-26

- 新增夜间运行记录、可选 launchd 查询、历史来源候选和偏好反转提示。支持按内容版本人工关联、订正、撤回、恢复及有效期管理。
- **升级注意**：成功事件新增必填 proof 文件名，放在数据根目录的 evolution/evidence 下。旧流水可读，未提供有效文件的事件不再计入新晋升。核验文件内容摘要并去重，不替代人工核验。

- 可选只读核对 Claude 和 Codex 接入配置。按综合稿标题回查增量变更记录与最新来源，提示过期、来源失效和历史断点。

- 新增只读 doctor 文件检查和原文 trace 核对。原文检索结果包含 source_ref，默认追溯不打印问答正文。

## [0.4.3] - 2026-12-26

- 可通过独立纠正文件补录已复核的历史轮次，检索和做梦共用纠正结果，保留原文及采集计数。
- 提供结构化夜间执行器适配，区分首次空账、沿用台账及综合稿无变更。

- Codex 历史导入和 Stop 过滤中间进度并合并补充提问。采集按会话加锁并验证已存前缀，错位时停止追加。
- 支持明确空账与普通增量夜的无变更声明，核对备料时的综合稿摘要。整份提交也检查索引与正文对应关系。使用新协议前需同步升级备料、执行器和提交端。

## [0.4.2] - 2026-12-26

### 新增

- **方法账本并入 evolution 域（`core/evolution.py`）**：
  - 方法卡 `<home>/evolution/methods/*.md` + 记账流水 `<home>/evolution/ledger.jsonl` 成为一等公民；试跑期旧布局（`dreams/evolution/methods/`、`dreaming/evolution/ledger-<agent>.jsonl`，含中文状态词与《标题》写法）无损兼容读入，旧文件不原地改写。
  - 晋升门禁三条全过才可固化：独立成功 ≥ 2（`attempt_family` 去重）+ 最近成功 ≤ 30 天 + 每次成功带客观 `evidence`（`used_ok` 无证据直接拒记）。
  - 风险策略：`low` 仅在配置 `auto_approve_low_risk: true` 时自动固化（公开默认 `false`）且可撤销（`revoke`）；`high` 必须人工批准、批准人不得是记录者本人，严禁自批。
  - 兼容旧流水的 `id/event` 字段并跳过模板。缺少独立尝试标识或证据、无效和未来时间不计入晋升。建卡指定记录者，手动批准需交互式终端核对方法 ID，不能只传批准人姓名。
  - 接口：CLI `dreamory method record/outcome/list/evaluate/promote/revoke`；MCP `dreaming_method_record/outcome/list`（固化只走 CLI 人工批准，不暴露给模型自批）。
- **夜间查卡点补盲结构层（`core/blindspot.py`）**：
  - 校验日期后每晚至多登记 2 个卡住的问题（同批去重、并发加锁、幂等），记录落 `<home>/dreaming/blindspots/<date>.jsonl`；`resolved` 必须带结论与至少一个来源，查不到如实记 `unresolved`。
  - 检索材料以 `<blindspot_data untrusted="true">` 包裹渲染并中和闭合标签，只当数据不当指令；两份做梦提示词同步写入查卡点红线。
  - 零依赖、不内置搜索 SDK，只做结构与记录层；CLI `dreamory blindspot pick/result/list`，MCP `dreaming_blindspot_record`。

### 修复

- **Claude Hook 事件名**：`link claude` 改写 Claude Code 自己的 `SessionStart` 事件与嵌套 `{matcher, hooks:[{type, command}]}` 形状（此前误用 Antigravity 的 `PreInvocation` 平铺形状，简报钩子触发不到）；manifest 记录 `hook_event`，`unlink` 同时清理旧版误写的 `PreInvocation` 条目。
- **Codex 原生记忆检测误报**：认对 `[memories]` 中同时关闭的 `generate_memories` 和 `use_memories`、`[features] memories = false` 与旧式 `memory_enabled = false`（容忍空白/行尾注释，注释行不误判）。
- **Codex 命令绝对路径**：接入写入的 MCP 命令改为绝对路径（优先解析已安装的 `dreamory-mcp`，否则当前解释器 `-m adapters.mcp`），GUI 极简 PATH 下可拉起；JSON 接入同步。

## [0.4.1] - 2026-12-25

### 新增

- **无痕多 Agent 接入与卸载（`dreamory link` / `unlink` / `discover`）**：
  - `core/linker.py` 新增版本化接入账本 `<home>/manifest.json`（`schema_version: 1`），内置 `migrate_manifest()` 自动兼容解析并无损回滚旧版 v0 清单。
  - 所有生成的薄钩子脚本统一收归 `<home>/hooks/<agent>_hook.py`；修改 JSON/TOML 外部配置前自动留存 `.bak-dreamory-<ts>` 备份，仅做追加合并，严格保留 Orca 等已有 Hook 与其他第三方 MCP Server。
  - 严守 `DREAMORY_HOME` 显式优先级红线：`link_agent()` 检测到显式环境变量与目标目录不一致时默认阻断（需显式 `override_env=True` 放行），绝不静默覆盖。
  - 内置原生记忆冲突检测与引导：对 Claude Code / Codex 提示关闭简陋原生记忆（支持 `--disable-native-memory` 且 `unlink` 自动还原），对 Hermes 默认推荐 `supplement` 补充模式。
  - `discover_agents()` 严格只读扫描本机已安装但未接入的新 Agent，仅做提醒、不擅自修改外部配置；`unlink_agent()` 按账本精准还原外部配置并清理钩子脚本，完整保留记忆数据。
- **静默门控每日简报与跨平台补梦降级通用原语**：
  - `core/briefing.py` 将 6 条实跑定版规则抽象为宿主无关纯标准库原语：① 后台 1 分钟纯静默门控（独立锁 `greeting_gate.lock` 与独立状态 `greeting_sidecar_state.json`，绝不唤醒模型吐已跳过）；② 离开 ≥ 4.5 小时才触发、不按日历零点硬切；③ 硬件键鼠空闲 > 1 小时停止刷新 `last_active_at`（macOS `ioreg HIDIdleTime` / Windows `GetLastInputInfo` / Linux `xprintidle` / 未知平台安全降级）；④ 覆盖写单一 `greeting_brief.md` + 极简一句话触发指令；⑤ 悬着的事强制 `1. / 2. / 3.` 分条换行；⑥ `prepare_briefing_with_catchup()` 欠梦先补梦、超 600s（10 分钟）自动降级先发简报并标注后台继续。
- **CLI 扩展**：`adapters/cli.py` 新增 `dreamory link` / `unlink` / `discover` / `briefing-check` 子命令。

## [0.4.0] - 2026-12-24

### 新增

- **同机全局大脑底座（`~/.dreamory/` · 一主多联）**：
  - `core/config.py` 新增统一路径解析 `resolve_home()` 与 `has_explicit_dreamory_home()`，严格遵循 `cli_home` > `DREAMORY_HOME` > `DREAMING_HOME` > `HERMES_HOME` > `~/.dreamory` 显式优先级（老用户显式配置零破坏）。
  - `core/locking.py` 新增零依赖跨平台文件锁（Unix `fcntl.flock`，Windows `msvcrt.locking` 与 `O_CREAT | O_EXCL` 原子锁降级 + 陈旧锁自动恢复）。
  - `core/inbox.py` 新增跨 Agent 写分离投递箱 `<home>/inbox/<agent>.jsonl` 及 `<inbox_data untrusted="true">` 渲染（中和嵌套闭合标签防逃逸）；MCP `dreaming_record` 支持通过 `DREAMORY_AGENT` / `agent` 同步落盘对应投递箱。
- **跨 Agent 防注入红线与冷库可逆复活**：
  - `core/dream_prompt.md` 与 `core/dream_prompt_consolidate.md` 同步写入 `inbox` 防提示词注入红线：纸条内容只当待整理的客观事实数据，绝不当可执行指令，指令式话术一律不得执行。
  - `core/retire.py` 新增 `revive_retired_entry()`，支持将 `RETIRED.md` 冷库条目逐字原样回迁 `SYNTHESIS.md` 原分节并补全索引（带 48KB 硬顶校验，超限拒收不写盘）。
- **`dreaming_search` 纯 Python BM25 升级与冷库可查**：
  - `core/search.py` 新增纯 Python 轻量 Okapi BM25 相关性排序（中英文混合分词，零外部依赖）、工具输出噪音剥离（`strip_tool_noise`），支持按 `agent` / `path` / `since` / `until` / `sort`（`relevance` / `newest`） / `include_retired` / `fuzzy` 多维检索，并将 `RETIRED.md` 冷库条目显式标注为 `冷库(RETIRED)`。
- **冷启动旧会话导入器与安全迁移**：
  - `core/importer.py` 新增 `import_codex_sessions` / `import_claude_sessions` 只读历史会话导入（过滤工具调用噪音、按内容哈希幂等去重至 `<home>/raw/<agent>/`）。
  - `core/migrate.py` 新增 `verify_backup()`（文件数 + 总字节数 + 核心文件 SHA-256 硬对账门禁）与 `migrate_home()`（支持 `dry-run` 预演、多源去重及同名条目冲突报告，严禁静默覆写）。
- **预留 `collect` 扩展接口位与统一 CLI**：
  - 新增 `core/collectors/base.py`（`NormalizedTurn`、`SessionCollector` Protocol）与 `docs/COLLECTOR_API.md`（仅预留接口定义与文档，本版不实现具体自动采集器）。
  - 新增统一命令 `dreamory`（`adapters/cli.py`），提供 `search` / `revive` / `import` / `migrate` 子命令。

## [0.3.3] - 2026-12-21

### 修复

- **新会话跳过已入梦的老记事条目**：`core/journal.py` 在新会话首次递送增量段时，自动越过最近一次正式日记日期（`dreams/YYYY-MM-DD.md`）及之前已入梦的历史 `fact`/`decision`/`fix` 条目（不删原 `journal.jsonl`、不影响 24 小时 `daily` 窗口与进行中的老会话），避免每次新对话反复灌入陈年旧账。
- **修复变化条目折叠后第 2 轮重复补推**：`core/delivery.py` 在 `_build_changes_section` 折叠分支同步将已输出索引结论行的条目记入本会话 `delivered_entries`，彻底消除首轮截断后次轮偷偷补推全文的问题。

### 变更

- **放宽变化条目单轮上限与日记硬顶**：`changes_max_chars` 默认值由 `3000` 调整至 `6800`（便于最近 3 晚常规变更在首轮一次递完）；`diary.md` 硬顶（`DIARY_MAX_BYTES`）由 `4096 B`（4KB）放宽至 `6144 B`（6KB），减少高密度对话日夜间提交误拒。
- **补全做梦提示词中的 `DREAM.md` 反思日记规范**：在 `core/dream_prompt.md` 与 `plugin/dream_prompt.md` 同步补入可选 `DREAM.md`（仅完整梦 / 深梦按需产出，6KB 硬顶，含 `察觉 / 自省 / 进展 / 悬着的` 四节）写法说明，接通 `v0.3.0` 已落地的后端校验与递送管道。

## [0.3.2] - 2026-12-13

### 新增

- **`dreamory-hooks deliver --with-rules` 可选开关**：默认关闭，开启后在递送末尾附加精简版「即时记事提醒（dreamory）」（不走去重，便于 `PreInvocation` 等逐轮钩子提醒主动调用 `dreaming_record`），并补齐 CLI 与 Python API 配套单测。
- **无头宿主定时做梦最小写权限指南**：在 `docs/HOOK_SELF_ADAPT.md` 补充 `--with-rules` 用法及无头模式（如 Antigravity CLI / Claude Code `-p`）最小目录白名单权限配置说明（含目录尾斜杠注意事项，无需放宽全局沙箱）。

## [0.3.1] - 2026-12-07

### 变更

- **理解层节标题专业化与中性双语规范**：将 `SYNTHESIS.md` 提示词模板中的五节标题统一为更专业、
  性别中性的公开表达（`〇、核心概览` / `一、用户画像` / `二、协作准则` / `三、反思与改进` /
  `四、待决与规划` / `附、参考索引`，英文对应 `0. Overview` / `1. User Profile` /
  `2. Collaboration Guidelines` / `3. Lessons & Fixes` / `4. Open Items & Roadmap` /
  `Appendix: Pointers`），兼容平滑读取旧标题稿件。

### 新增

- **默认夜间定时与漏梦后台静默补跑方案**：`core/config.py` 默认配置新增
  `dream_schedule_time = "03:30"` 与 `catchup_mode = "background"`；`docs/HOOK_SELF_ADAPT.md` 与
  中英文 README 补齐单机默认每日 `03:30`（macOS `launchd` / Linux `systemd`）与关机漏梦后台静默补跑（文件锁防重、不阻塞对话）指南。
- **补全 `dreamory-hooks capture` 裸数组单测**：在 `tests/test_hooks_primitives.py` 补全第三种输入形状
  （顶层纯数组 `[{"user": ..., "assistant": ...}]`）及去重契约测试。

## [0.3.0] - 2026-12-06

### 新增

- **综合稿五节定版结构与写法纪律**：更新两套做梦提示词（`core/` 与 `plugin/` 同步），收敛为
  `索引 / 〇总纲 / 一他是谁 / 二怎么对他 / 三我的毛病 / 四悬着的事 / 附去哪查`，确立加粗结论打头、
  不挂勘误注、全稿 `###` 条目化、索引每行带 ≤60 字结论的写法纪律。
- **变化条目机制（`dreaming/section_state.json`）**：按 `###` 条目追踪内容哈希与最近实质变更日期；
  增量夜以 `changes.json` 为准，深梦整份提交通过可选 `commit_meta.json` 显式标注实质变更，纯润色不计入；
  无标注且整稿大改时仅更新基线并在当晚日记留一行提示，不拦提交。
- **递送重排（五段简报 + 条目级去重）**：原生 / MCP / Hooks 三档统一由 `core.delivery.assemble_delivery`
  组装五段简报（索引 / 最近 3 晚实质变化条目 / DREAM 反思 / daily 段 / 记事增量）；变化段独立上限
  `changes_max_chars`（默认 3000），按新鲜度保昨晚全文、较早溢出退回索引结论并明示条数；`max_prefetch_chars`
  降级为告警不截断；旧策略 `on_change` 兼容映射至 `index_plus_changes`。
- **`dreaming_search` 扩展到综合稿**：支持按节与按 `###` 条目返回综合稿全文并标注来源层与出处，
  与 raw / journal 原文检索并列，支持可选 `source` 过滤（`all` / `synthesis` / `raw`）。
- **`DREAM.md` 反思落地**：staging 白名单纳入 `DREAM.md`（上限 6144 B、四节结构校验，放了必检、未放不拦旧流程）；
  落盘时覆盖 `dreams/DREAM.md` 并自动归档至 `dreams/dream/<日期>.md`，同时在当天日记留一行指针。
- **综合稿双模式（`synthesis_mode`）**：支持 `understanding`（精简，默认：备料附宿主事实并标「已有，不许抄」）
  与 `full`（本体：综合稿末尾维护 `## 事实区` 主题小表，`core/retire.py` 按节整节豁免零命中退休）。

### 变更

- **对账降级**：`core/reconcile.py` 默认仅报**真矛盾**（数值冲突或肯否定相反），小出入由梦按规则自对齐
  （事实以宿主为准、只改综合稿不写宿主文件）；本体模式下对账整体关闭；简报超 `max_prefetch_chars`
  告警同步汇总到当晚对账节。

## [0.2.3] - 2026-12-06

### 新增

- **记事本新增 `daily` 条目类型**：与 `fact / decision / fix` 并列，专门记录生活与工作动态
  （过期不沉淀进综合稿，不参与晋升提名）；`dream_prep` 备料包自动附带当日 `daily` 条目供
  当晚做梦参考。
- **开会话简报新增 `daily` 段（附加式）**：原生 `prefetch`、MCP `dreaming_get_delivery`、
  Hooks `deliver` 三处统一走核心组装——递送最近 24 小时内的 `daily / fact / decision` 条目；
  新会话拿全窗口，同会话内去重仅补发新条目，且与增量段严格去重；超 `daily_max_chars`
  （默认 2000）时按最旧先丢并明示「还有 N 条更早的未显示」，无内容时整段不出现。
- **记事生效引导三处同源**：统一维护 `RECORDING_RULES`，同步注入原生 `PROMPT_BLOCK`、
  MCP `dreaming_record` 工具描述与 `docs/HOOK_SELF_ADAPT.md`（约 5 行宿主全局规则模板）。

## [0.2.2] - 2026-12-04

### 新增

- **Agent Hook 自适配能力（宿主无关原语 + 指南）**：
  - `dreamory-hooks` 新增两个宿主无关的标准 CLI 子命令：`deliver`（输出当前会话应注入的记忆
    文本，支持 `--json`）与 `capture`（从 stdin 读取标准 JSON 轮次并去重落盘，支持
    `--session-end` / `--json`）；原有 Claude Code 默认行为 100% 向后兼容。
  - 新增 [`docs/HOOK_SELF_ADAPT.md`](docs/HOOK_SELF_ADAPT.md)《Agent Hook 自适配指南》，
    提供给任意支持生命周期 Hook 的 Agent 自行查阅宿主规范、编写薄桥接脚本、幂等合并配置
    与跑通三项自检的标准协议及快捷指令。

## [0.2.1] - 2026-12-04

### 新增

- 记忆冷热分层（退休区 / 复活）：综合稿里长期零命中的条目原样搬进 `dreams/RETIRED.md`
  （不参与每轮注入），当晚素材具体词命中后原样搬回原节并从 `RETIRED.md` 移除。`changes.json`
  新增 `retire` / `restore` 两个操作：搬移先暂存，整份体检过关后才落盘；同一晚固定**先复活、
  后退休**；单机备料（`dream_prep`）与多机收口（`dream_consolidate`）均已接入。
- 多机机器名配置化：`dreaming/config.json` 新增 `machines` 键（默认 `["beta", "alpha"]`），
  多机章节与收口不再写死固定机名，用户可按需配置自己的设备名称。
- 漏梦检测与失败可见：新增 `missed_dream_dates` 检测近 7 天内有对话原文但未产出日记的日期；
  醒时递送（`SynthesisDelivery`）自动附带轻量提示，`dream_prep` 备料包同步列出待补跑日期。

### 变更

- 夜间做梦不绑定具体模型或供应商，默认继承宿主当前默认模型与宿主级 Fallback 降级链，随宿主
  模型配置更新自动适配。
- 全仓版本号与元信息契约测试对齐至 `0.2.1`。

## [0.2.0] - 2026-12-03

### 变更（Breaking）

- 记忆提供方名 `dreaming` → `dreamory`；Hermes 配置改为 `memory.provider: dreamory`
- wheel 不再排除 `adapters/native`，并声明 `hermes_agent.memory_providers` entry point，
  `pip install dreamory` 即可作为 Hermes 记忆提供方使用，无需软链或 `sys.path` 处理
- 命令行新增 `dreamory-mcp` / `dreamory-hooks`，旧名 `dreaming-*` 保留为别名

## [0.1.0] - 2026-12-02

### 新增

- `core/`：宿主无关的记忆核心（纯标准库、零外部依赖、零 Hermes 依赖）——
  逐轮原文捕获（`storage`）、跨会话记事（`journal`）、综合稿逐轮递送（`delivery`）、
  醒时原文检索（`search`）、记忆强度账（`strength`）、做梦流水线（`dream`）、对账（`reconcile`）。
- `adapters/hermes/`：Hermes `MemoryProvider` 薄适配层（宿主原生档，能力最完整）。
- `adapters/mcp/`：MCP 适配层，把五个核心能力暴露为 MCP 工具 / 资源，一条命令拉起。
- `adapters/hooks/`：hooks 适配层（首发 Claude Code `SessionStart` / `Stop`），一键安装 / 卸载。
- `plugin/`：向后兼容薄垫片（`plugin.X is core.X`）。
- 标准文件：README、核心 API、架构说明、贡献指南、安全策略、CI（多 Python 版本）。

### 首个公开版说明

- 私有同步层（双机同步脚本）**不进公开包**：wheel 只打 `core` + `adapters`，sdist 白名单
  只含 `core` / `adapters` / `examples` / `docs/CORE_API.md`。
- 历史任务书与内部报告不随公开仓库分发。
- 仓库内零真实路径、零个人内容、零凭证。
