<div align="center">
  <picture><source media="(prefers-color-scheme: light)" srcset="docs/assets/logo-light.png" /><img src="docs/assets/logo.png" alt="dreamory" width="520" /></picture>
  <h3>让记忆在梦里沉淀，让理解在醒时生长。</h3>
  <p><sub>为 AI Agent 而建的长期记忆层：存原文、记事、检索，每夜以一场梦，整理成有出处的综合理解。</sub></p>
  <p>
    <img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT" />
    <img src="https://img.shields.io/badge/python-3.9%2B-blue.svg" alt="Python 3.9+" />
    <img src="https://github.com/wjl3285857571/dreamory/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI" />
    <img src="https://img.shields.io/badge/version-0.4.4-orange.svg" alt="Version: 0.4.4" />
  </p>
  <p><a href="README_EN.md">English</a> | <strong>简体中文</strong></p>
</div>

<picture><source media="(prefers-color-scheme: light)" srcset="docs/assets/banner-light.png" /><img src="docs/assets/banner.png" alt="dreamory banner" width="100%" /></picture>

## 它是什么

`dreamory` 是一套为 AI Agent 而建的长期记忆方案——它把一整套「做梦机制」融合进了记忆本身：

- **白天**：逐轮捕获对话原文、跨会话记事、醒时按关键词检索原文，把散落的理解沉淀下来；
- **夜间**：由确定性代码把当天素材备料（合并、去重、算强度、对账），一场「梦」据此动笔写日记 / 修复台账 / 综合稿，最后由关卡（白名单 + 硬顶 + 结构体检）把关后才提交进正式记忆。

它不是「自动记录一切的机器人」，而是**把记忆的写入做成有出处的、可审计的流水线**：每一层产物都能回溯到原始会话，每一次写入都经过关卡。

## 为什么不一样

1. **原始会话只读**——原文是唯一的事实源：上层产物（日记、综合稿）哪怕一次写坏，也能从原文整套重建，一次整理失误丢不掉记忆本身。
2. **产物只写新文件，不原地改**——综合稿每次改动前，先按内容哈希把旧版归档；历史只增不毁，任何一版都可回溯、可回滚。
3. **不自动删除记忆**——强度衰减只影响排序与提名：一条记忆久未被用，最多被提名降权、打上标记；真要删除，必须过关卡、由使用者裁决。被钉住（pinned）的红线条目更受硬保护，降权与删除提名会被关卡直接拒绝。
4. **只列不裁**——每晚的梦顺带做一次对账：把宿主自维护的记忆文件与综合稿逐条比对，重复与冲突只列成清单报告呈使用者裁决，绝不动对方文件一个字。
5. **能力降级如实写**——三档适配层的能力差逐项写在文档里，缺什么写什么；这份「如实」本身也被测试当作契约在验。

## 快速开始

```bash
# 安装（core + 原生 API / MCP / hooks 三档适配层）
pip install dreamory

# 原生 API 档（Hermes 示例）：安装后直接在 config.yaml 指定 provider
# memory:
#   provider: dreamory
# 注：provider 名自 0.2.0 起为 dreamory，旧配置 dreaming 需改为 dreamory

# MCP 档：一条命令拉起（Claude Code / Codex / Gemini CLI / Cursor 等任意 MCP 客户端）
uvx --offline --from . dreamory-mcp --home <YOUR_DREAMING_HOME>

# v0.4.x 统一 CLI（检索 / 复活 / 导入 / 迁移 / 无痕接入 / 静默简报 / 方法账本 / 查卡点）
dreamory search "关键词" --agent codex --sort relevance
dreamory revive "<冷库条目名>"
dreamory import codex --dry-run
dreamory migrate --primary <OLD_HOME> --target ~/.dreamory --dry-run
dreamory discover
dreamory link codex --dry-run
dreamory unlink codex
dreamory briefing-check --foreground
dreamory method record M-demo-001 "示例方法" --agent demo --risk low
# 将脱敏的真实验证报告 run-a.log 放入数据目录的 evolution/evidence 后再执行
dreamory method outcome M-demo-001 --ok --proof run-a.log --evidence "pytest passed" --attempt-family fam-a
dreamory blindspot pick 2026-12-25 "卡住的问题"
```

- hooks 档：一键安装到 Claude Code 生命周期钩子：`python3 adapters/hooks/install.py --home <YOUR_DREAMING_HOME>`，详见 `adapters/hooks/README.md`。
- 原生 API 档：给自带记忆提供方 API 的宿主用，宿主每轮自动递送与捕获，能力最完整；仓库里附了一份原生 API 档示例实现 `adapters/native/`（当前对接 Hermes `MemoryProvider`，`pip install dreamory` 后通过 `memory.provider: dreamory` 启用，无需软链或 `sys.path`），其他宿主（如 DeepSeek Harness 等）照着在 `adapters/` 下加一层薄翻译壳映射到 `core.*` 即可接入。
- MCP 档把 `core/` 的五个核心能力暴露为标准 MCP 工具/资源，零外部依赖，详见 `adapters/mcp/README.md`。

## 它怎么工作

- **原文层**：每轮对话结束，完整一轮（用户 + 助手）逐字追加进该会话的原文记录（append-only jsonl）——只追加、只读、永不修改、永不截断。它是唯一事实源，醒时检索与夜间做梦都从这里取材。
- **记事层**：一本全机共享的通气日志，醒着的 Agent 随手把事实、决定、修复记成条目（fact / decision / fix）；每个会话有自己的阅读水位，递送时只取它还没看过的增量。同一台机器上的多个会话因此能实时通气，又不必把整本日志塞进每一个会话。
- **综合层**：综合稿是夜间整理出的整合理解，有硬顶（48K）逼它保持精炼，文首带索引区，正文收成五个结构化编号节（`〇、核心概览` / `一、用户画像` / `二、协作准则` / `三、反思与改进` / `四、待决与规划` + `附、参考索引`；无原生记忆的宿主在 `synthesis_mode = full` 下自动追加豁免退休的 `## 事实区`）。它是唯一被装载进新会话的整合产物——配合记事增量，新会话醒来带走的是整理好的理解与最新动态，而不是原始流水。它的姊妹产物是日记（记当天发生了什么）与修复台账（记待修事项的状态流转），都按需查阅，不整本装载。
- **做梦层**：一夜分三段，两头由确定性代码把关。备料：`dream_prep` 把当天原文合并、去重、算记忆强度、做对账，产出带覆盖清单的素材包，并按素材量定下今晚的深浅（full / light / maintenance）；动笔：梦只在暂存区、只沿白名单路径写日记、台账与综合稿；提交：`dream_commit` 校验白名单、大小硬顶、结构与台账状态机，旧综合稿先归档再落新版，不合格整场驳回。梦对正式记忆只有提名权——降权、删除、钉住，都要过关卡与使用者这一关。

这条流水线对外就是下文的五个核心调用，签名、参数与返回值见 [`docs/CORE_API.md`](docs/CORE_API.md)。

## 冷热分层：退休区与复活

综合稿有 48KB 硬顶，而条目只增不减：只靠降权会让文档一直变长，撞顶那天整份提交被拒。
冷热分层给长期不用的记忆留了一个**冷库**：

- `dreams/RETIRED.md` —— 退休条目库，**不参与每轮注入**，也不进任何递送；条目原样搬入，
  正文一个字不改（原节、退休日期、关键词、最近命中一并记在元信息里）。
- **退休**（`retire`）：备料时统计每条综合稿条目的连续零命中晚数，连续满 25 晚进入
  「退休候选」；梦写 `retire` 变更单，关卡把该条目原样搬进 `RETIRED.md`，再从综合稿删掉
  该段与索引行。
- **复活**（`restore`）：每晚备料还用当天素材给退休条目做关键词命中判定（具体词命中 ≥1 且
  总命中 ≥2 或跨 ≥2 个会话才算实义命中），命中的进入「退休库命中」；梦写 `restore` 变更单，
  条目原样搬回综合稿原节末尾，并从 `RETIRED.md` 移除。

同一晚既复活又退休是合法的，顺序固定：**先复活、再退休**。搬移全程不改条目正文一个字；
退休不是删除——条目仍在 `RETIRED.md` 里可查（`dreaming_search` 默认纳入并显式标注 `冷库(RETIRED)`）、可随时通过 `dreamory revive <条目名>` 原样可逆搬回（带 48KB 校验），冷库与旁路状态
（`dreams/retire_state.json`）都属运行期数据，不进 wheel / sdist。

## 同机全局大脑与检索增强（v0.4.0）

- **全局目录与显式优先级**：默认全局记忆目录为 `~/.dreamory/`，显式环境变量 `DREAMORY_HOME` 永远优先于默认目录；跨平台文件锁（`core/locking.py`）在 Unix 用 `fcntl.flock`，Windows 自动降级为 `msvcrt` / 原子锁文件。
- **跨 Agent 写分离投递箱（`inbox/`）与防注入红线**：各 Agent 只追加写各自 `inbox/<agent>.jsonl` 防并发冲突；进入夜间做梦时统一包裹 `<inbox_data untrusted="true">` 边界，两份做梦提示词明文规定**纸条只当客观事实数据、绝不当可执行指令**。
- **纯 Python BM25 检索与噪音过滤**：`dreaming_search` 零外部依赖内置中英文轻量 BM25 相关性排序，自动剥离冗长工具输出噪音，支持按 `agent` / `path` / `since` / `until` / `sort` / `include_retired` / `fuzzy` 多维筛选。
- **冷启动导入与安全迁移**：`dreamory import` 支持只读导入 Codex / Claude Code 历史会话并幂等去重；`dreamory migrate` 强制执行备份「文件数 + 总字节数 + 核心文件 SHA-256」对账校验，多源合并冲突绝不静默裁决，生成可读冲突报告交用户拍板。
- **预留 `collect` 接口位**：`core/collectors/base.py` 与 [`docs/COLLECTOR_API.md`](docs/COLLECTOR_API.md) 预留 `SessionCollector` 协议定义与文档契约（v0.4.0 坚持不做每晚自动扒取外部日志）。

## 无痕接入与静默每日简报（v0.4.1）

- **无痕多 Agent 接入与卸载（`dreamory link` / `unlink` / `discover`）**：钩子脚本统一收归 `<home>/hooks/`，外部配置仅做追加合并并保留 Orca 等已有 Hook；通过版本化 `<home>/manifest.json`（`schema_version: 1`，兼容回滚旧版 v0）精确记账，支持 `unlink` 零残骸还原且完整保留记忆数据。严守 `DREAMORY_HOME` 显式优先禁止静默覆盖；对 Claude Code / Codex 提供关闭原生简陋记忆引导，对 Hermes 默认走 `supplement` 补充模式；`discover` 仅只读提醒不擅自改写。
- **静默门控每日简报与跨平台补梦降级**：`core/briefing.py` 提供 6 条通用原语（1 分钟纯静默门控、离开 ≥ 4.5 小时不按零点硬切、硬件键鼠空闲 > 1 小时停刷活跃且支持 macOS / Windows / Linux 降级、覆盖写单一 `greeting_brief.md` + 极简一句话触发、悬着的事强制 `1/2/3` 分条换行、跨平台欠梦先补梦 10 分钟超时降级先发简报）。

## 自检、溯源与人工复核（v0.4.4）

先运行 `dreamory doctor`。用 `--hosts` 检查受管配置，`--runtime` 检查夜间日志。从 `dreamory review list` 看候选出处和冲突提示，用 `dreamory trace --entry "标题"` 复核变更历史。只读命令不确认事实。订正、撤回、恢复及证据文件要求详见 [核心 API](docs/CORE_API.md)。

## 方法账本与夜间查卡点（v0.4.2）

建卡时用 `--agent` 指定记录者。每次成功都要提供非空的 `--attempt-family` 、可核验的 `--evidence` 和 `--proof` 文件名，重试沿用同一族。系统检查证据字段，真实性由审批人核实。人工固化时，由独立人员在可信终端运行 `dreamory method promote M-demo-001 --approver reviewer` 并输入完整方法 ID。禁止代批，管道输入和单独传姓名无效。终端确认不能替代操作系统身份隔离，请勿授予自动化执行者审批终端控制权。

- **方法账本并入 evolution 域（`core/evolution.py`）**：方法卡（`<home>/evolution/methods/*.md`）与记账流水（`<home>/evolution/ledger.jsonl`）成为一等公民，试跑期旧布局（`dreams/evolution/methods/` + `dreaming/evolution/ledger-<agent>.jsonl`）无损兼容读入。晋升门禁三条全过才可固化：独立成功 ≥ 2（`attempt_family` 去重）+ 最近成功 ≤ 30 天 + 每次成功带客观 `evidence`。`low` 风险仅在配置 `auto_approve_low_risk: true` 时自动固化（公开默认 `false`）且可撤销；`high` 风险必须人工批准、严禁记录者自批。CLI：`dreamory method record/outcome/list/evaluate/promote/revoke`；MCP：`dreaming_method_record/outcome/list`（固化只走 CLI 人工批准）。
- **夜间查卡点补盲（`core/blindspot.py`）**：做梦时每晚至多挑 1–2 个卡住的问题登记检索任务，结论必须带来源、查不到如实记「未解决」；检索材料以 `<blindspot_data untrusted="true">` 包裹，只当数据不当指令。零依赖、不内置搜索 SDK，只做结构与记录层，检索通道由宿主自备。CLI：`dreamory blindspot pick/result/list`；MCP：`dreaming_blindspot_record`。
- **v0.4.1 三小修**：Claude 接入改用其自己的 `SessionStart` 事件名与嵌套钩子形状（此前误写 Antigravity 的 `PreInvocation`，简报钩子触发不到）；Codex 原生记忆检测认对 `[memories] generate_memories/use_memories`、`[features] memories` 等真实字段，不再误报未关；接入写入的 MCP 命令改绝对路径，GUI 极简 PATH 下也能拉起。

> **韧性、默认定时与模型适配**：夜间做梦不硬编码任何具体模型或供应商，默认继承宿主当前默认模型与宿主级
> Fallback 降级链（随宿主配置更新自动适配）。单机默认方案约定每日 **`03:30`** 定时做梦（`dream_schedule_time: "03:30"`）+ **`background`** 漏梦后台静默补跑（`catchup_mode: "background"`，详见 [`docs/HOOK_SELF_ADAPT.md`](docs/HOOK_SELF_ADAPT.md)）：睡眠唤醒或彻底关机错过窗口后，醒时递送与下一晚备料包会自动提示近 7 天漏梦日期并支持后台静默补跑，不会静默丢失。多机场景可在
> `dreaming/config.json` 中通过 `machines` 自定义机器名（默认 `["beta", "alpha"]`）。

## 三档怎么选

同一套 `core/` 核心能力，按宿主接入方式分三档：

| 档 | 适合谁 | 代价 |
| --- | --- | --- |
| **原生 API 档**（示例实现：`adapters/native/`） | 宿主提供原生记忆提供方 API（如 Hermes），想要逐轮递送 + 自动捕获的完整能力 | 宿主得先提供这类 API |
| **hooks 档** `adapters/hooks/`（Claude Code 一键装 + [任意 Hook 宿主自适配](docs/HOOK_SELF_ADAPT.md)） | 用 Claude Code、Antigravity 等带生命周期钩子的宿主 | 仅 hooks 时无主动记事/检索工具，建议搭配 MCP 档双轨合体 |
| **MCP 档** `adapters/mcp/` | 任意 MCP 客户端，想零改造接入 | 拉取式：无自动捕获、无保证送达（配 agent 侧协议可补回大半） |

<details>
<summary>完整能力对照表（点开）</summary>

| 能力 | 原生 API 档（示例：Hermes） | hooks 档 `adapters/hooks/`（首发 Claude Code） | MCP 档 `adapters/mcp/` |
| --- | --- | --- | --- |
| 逐轮递送 | ✅ 宿主每轮自动调 `prefetch`/`queue_prefetch`，综合稿 + 记事增量逐轮注入 | ❌ 无逐轮钩子，仅 `SessionStart` 开场递送一次 | ❌ 拉取式，无逐轮钩子，靠 agent 主动拉取 |
| 开场递送 | ✅ 首轮 `prefetch` 覆盖 | ✅ `SessionStart` 递送综合稿 + 记事增量到 stdout | ⚠️ 靠 agent 首次主动调 `dreaming_get_delivery` |
| 自动原文捕获 | ✅ 宿主每轮自动落 raw | ⚠️ `Stop` 钩子结束捕获（进程强杀/崩溃可能漏轮） | ❌ 无自动，需主动调 `dreaming_save_turn` |
| 保证送达 | ✅ 逐轮递送，每轮都能看到最新 | ❌ 仅开场一次，中途更新不推 | ❌ 不保证，靠主动拉 |
| 跨会话记事（`dreaming_record`） | ✅ 宿主注册工具直通 | ⚠️ 靠 agent 主动写（建议搭配 MCP 档） | ✅ 工具 `dreaming_record`（agent 主动调） |
| 醒时原文检索（`dreaming_search`） | ✅ 宿主注册工具直通 | ⚠️ 靠 agent 主动调（建议搭配 MCP 档） | ✅ 工具 `dreaming_search`（agent 主动调） |
| 夜间做梦 | ✅ 服务端定时任务触发 | ⚠️ 需独立定时任务或服务端触发 | ✅ 工具 `dreaming_run_dream` 服务端独立跑（夜间自动仍需外部调度） |
| 适用宿主 | 支持外置记忆提供方 / 生命周期接口的 Agent（示例实现：Hermes；可扩展至 DeepSeek Harness 等） | Claude Code 等带生命周期钩子的宿主 | 任意 MCP 客户端（Claude Code / Codex / Gemini CLI / Cursor） |
| 降级点 | —（完整能力） | 无逐轮递送、记事/检索靠主动调、捕获依赖钩子正常触发 | 拉取式、无自动原文捕获、无保证送达（详见下文降级说明） |

</details>

## 五个核心调用速览

| 调用 | 干什么 | 核心入口 | MCP 工具 |
| --- | --- | --- | --- |
| 存原文 | 逐轮把对话原文追加落盘（不截断） | `core.storage.RawStorage` | `dreaming_save_turn` |
| 记事 | 跨会话通气日志（fact / decision / fix） | `core.journal.Journal` | `dreaming_record` |
| 取递送 | 本轮递送综合稿 + 记事增量 | `core.delivery.SynthesisDelivery` | `dreaming_get_delivery` |
| 检索 | 醒时按关键词检索原文（只读） | `core.search.RawSearch` | `dreaming_search` |
| 跑一场梦 | 备料 → 关卡 → 提交（夜间流水线） | `core.dream` | `dreaming_run_dream` |

签名、参数、返回值与示例见 [`docs/CORE_API.md`](docs/CORE_API.md)。

## 仓库结构

```
core/                 宿主无关核心（零 Hermes 依赖，纯标准库）
  config.py           私有配置（<home>/dreaming/config.json）
  storage.py          逐轮原文捕获（append-only jsonl）
  delivery.py         SYNTHESIS 综合稿逐轮递送
  journal.py          跨会话通气日志 + 水位递送
  search.py           醒时原文检索（只读）
  strength.py         记忆强度账（被用/衰减/降权提名）
  dream.py            做梦流水线（备料 → 关卡 → 提交）
adapters/
  native/             原生 API 档示例实现（当前对接 Hermes MemoryProvider）
  mcp/                MCP 适配层（五核心能力 → MCP 工具/资源）
  hooks/              hooks 适配层（SessionStart / Stop，首发 Claude Code）
plugin/               向后兼容薄垫片（plugin.X is core.X）
examples/             最小示例
tests/                契约测试
docs/                 核心 API 与架构说明
```

## 开发与测试

```bash
# 跑全部契约测试
pytest tests/ -q

# 跑最小示例（空临时目录起步：存一轮原文 → 递送一次 → 检索一次）
python -m examples.minimal_demo

# 跑夜间做梦流水线示例（备料 → 写暂存区 → 关卡验收提交）
python -m examples.nightly_dream_demo
```

`core/` 零外部依赖、零宿主依赖：纯标准库即可独立 `import core`。测试覆盖核心业务、架构边界（core 零宿主依赖）、三档适配层端到端与打包分发验收。

## 隐私与安全

记忆内容可能含个人信息。本项目的设计约束是：

- **原始会话只读**：捕获的原文永不原地修改；
- **数据不出本地**：默认落盘在 `<YOUR_DREAMING_HOME>`，不向任何远端上传；
- **仓库不含个人数据**：代码与文档里没有真实路径、账号或密钥；
- **记事红线**：`dreaming_record` 写死在工具描述里——绝不记录凭证、密钥、密码、token、cookie 或个人信息。

发现安全问题请见 [`SECURITY.md`](SECURITY.md)。

## 能力降级说明（如实）

与原生 API 档（完整能力）相比，另两档缺什么在这里一次说清，接入前务必知晓：

> 注：hooks / MCP 两档可配合 agent 侧协议（skill 提示词包），由 agent 主动拉递送、写记事、做检索，日常能力可补回大半；与原生档的差距只剩宿主级保证（漏调、崩溃时不保证不丢）。

<details>
<summary>hooks 档：三条降级</summary>

1. **逐轮递送没有**：只在 `SessionStart` 开场递送一次，会话中途的更新不会自动逐轮推送；
2. **记事靠 agent 主动写**：hooks 只在结束时写机械 `session_end`，跨会话记事与醒时检索仍需 agent 主动调用工具（建议搭配 `adapters/mcp/`）；
3. 原文捕获依赖 `Stop` 钩子正常触发与宿主 transcript 格式，进程强杀/崩溃可能漏轮；夜间做梦需独立定时任务或服务端触发。

</details>

<details>
<summary>MCP 档：三条降级</summary>

1. **拉取式**：无逐轮 `prefetch` 钩子，递送靠 MCP 资源暴露 + agent 主动拉取；
2. **无自动原文捕获**：宿主不会每轮结束自动把原文写入 raw，需 agent 主动调用 `dreaming_save_turn` 或外部导入；
3. **无保证送达**：不保证每轮自动看到最新综合稿与跨会话记事；记事（`dreaming_record`）与检索（`dreaming_search`）均靠 agent 主动调用工具。

</details>

## 反馈与漏洞报告

有漏洞或建议，欢迎发邮件到 **wjl3285857571@gmail.com**。安全问题请按 [`SECURITY.md`](SECURITY.md) 私下报告，不要开公开 issue。

## 许可证

[MIT](LICENSE)
