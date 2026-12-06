# 变更日志

本项目遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.0.0/) 与
[语义化版本](https://semver.org/lang/zh-CN/)。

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
