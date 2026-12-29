<div align="center">
  <picture><source media="(prefers-color-scheme: light)" srcset="docs/assets/logo-light.png" /><img src="docs/assets/logo.png" alt="dreamory" width="520" /></picture>
  <h3>让记忆在梦里沉淀，让理解在醒时生长。</h3>
  <p><sub>为 AI Agent 而建的长期记忆层：存原文、记事、检索，每夜以一场梦，整理成有出处的综合理解。</sub></p>
  <p>
    <img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT" />
    <img src="https://img.shields.io/badge/python-3.9%2B-blue.svg" alt="Python 3.9+" />
    <img src="https://github.com/wjl3285857571/dreamory/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI" />
    <img src="https://img.shields.io/badge/version-0.4.8-orange.svg" alt="Version: 0.4.8" />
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

## v0.4.8 统一库快速开始

想在一个助手里定方案，再换到另一个助手接着做？在干净的 Python 3.9+ 环境安装本地源码，确认 Python 自带的 SQLite 支持 FTS5。运行时只用标准库。旧安装保持原状，试用请选独立数据目录，并检查同一宿主有无旧采集命令。

```bash
python -m pip install .
export DREAMORY_HOME="$HOME/.dreamory-local"
dreamory discover
dreamory setup codex claude
dreamory doctor --hosts --runtime
```

`discover` 仅读安装、配置和本机可见的时间冲突。`setup` 后重启所选宿主，根据输出的 `guidance` 核对钩子和 MCP。`config_only` 表示仅配置，`partial` 表示收到部分调用，`ports_observed` 表示所需入口都被调用过。可用一条虚构的决定做端到端核对。安装、信任、实际发出和对话中采用是四件事。

| 接入 | 采集与接续 | 需要核对 |
|---|---|---|
| Codex、Claude Code、Antigravity | Hooks 保存结束时的发言，按开场和当前问题递送，MCP 支持主动查询和记事 | 在宿主检查 Hooks 与 MCP，Codex 需在 `/hooks` 核对并信任。未授权时自动路径不可用 |
| Hermes | `dreamory setup hermes` 保留内置记忆，用 MCP 补充。可用 `--export hermes=FILE.jsonl` 导入指定的会话导出 | 仅 MCP 时需要主动调用。`--native hermes` 限已经加载本提供方的独立实例 |
| 其他宿主或转发器 | `dreamory setup editor --log editor=DIR --actor editor=codex` 导入授权 JSONL | 仅日志在下次同步时更新。无匹配接口时只提供手动接入，转发器保留独立权限 |

### 先试一次接续

默认各端只读自己的授权范围。要让 Claude Code 收到 Codex 之后明确的项目决定，在本地执行 `dreamory setup codex --share-decisions codex=claude`。在 Codex 说“白鹭项目封面决定用靛蓝”，结束本轮，再到 Claude Code 问“白鹭项目封面用什么”。下一轮改为“白鹭项目封面改用青绿”，问现状和当时的决定应能区分，并带发言者和采集来源。

- 该选项只适用于新写入的简短非私人项目决定。历史、无法确认时间的转录、回复、夹杂隐私的内容不自动转发。接收端可以看到决定句。规则无法理解任意自然语言的隐含私密信息，敏感场景请保持默认隔离，只对明确核准的条目单独授权。
- `dreamory setup codex --share-decisions codex=` 收回此通道授权。单条人工授权独立管理。订正、撤回后，旧引用失效。已交付给宿主的聊天上下文由该宿主管理。
- 需要补历史时加 `--history codex`。新消息先接通，历史按最近修改分批补录。`dreamory sync` 续跑并显示缺口，`doctor --hosts --runtime` 可查上次进度。原始转录、索引、Markdown、独立快照都含本地私有数据，不要提交或直接挂给助手。宿主绑定约束 Dreamory 的接口，同一系统账户的任意文件读取需要另行隔离。

### 夜间整理和回退

```bash
dreamory setup codex --dream-at 03:25 --brief-at 08:10 --receive codex
dreamory sync --review-host codex
dreamory memory status
dreamory search "白鹭项目封面" --memory-host codex --fuzzy
dreamory unlink --all
```

两个时间都可独立设为 `off`。推荐时间默认不启用。维护进程随受保护的 MCP 运行，按本机时间在下次唤醒补跑。没有常驻 MCP 时需运行 `dreamory sync`。晨报在所选端到点后下一次支持的递送中出现，无变化时静默。`unlink` 只移除归属明确的接入项，保留记忆和第三方配置。

`sync --review-host` 只估算。可选模型复核需要另行明确指定可信本地程序和预算。安装不会调用模型或发布 Skill。迁移旧库、保管校验值、重建和独立恢复见 [统一库 API](docs/CORE_API.md)。原有单宿主版本和旧 CLI 继续可用，请勿把两种采集方式接到同一宿主。

## 分层迁移预演（v0.4.7）

`dreamory shadow --home /path/to/dreamory --supplement /path/to/second-home`
仅在临时目录中建立影子副本，校验后清理，标准输出只有计数、状态和代号。
第二来源可省略。源目录需含 `dreams/SYNTHESIS.md`。单独运行此命令不会接管宿主钩子、夜间写入或对话递送。

- 只读清单见 `core/shadow.py::PATTERNS`，覆盖综合稿、日记、归档、原始会话、订正、待核及部分镜像和账本。
  不含宿主原生记忆、运行配置、数据库等，不能替代整机备份。要求源在取样时保持稳定，源发生变化应重试。
- 需要保留原文时显式指定 `--output /private/shadow`，使用与源分离的专用私有目录（POSIX 0700），不要放在代码仓库、同步盘或共享目录内。
  每一代都是完整副本，含个人原文，未另加密。代号是完整性摘要，不是签名。相同输入复用同一代。
- 后续可加 `--previous /private/shadow/<代号>`。对比逐行摘要并重建全量视图，非增量复制。
  `rewritten_files` 表示旧前缀断裂，须复核；不自动合并。源路径与来源标签需保持一致。
- 未确认的综合稿条目按来源和原章节分组待核，分组不自动授予共享权限。空核心稿只表示没有已批准的路由。撤回、过期条目不进可读视图。
  同标题不同正文列冲突；相同正文不据此认定为独立证据。会话来源匹配只有提示作用。
- 测试接口 `build(routes=...)` 接受按条目 ID 绑定的版本和目标（core、topics/名称、agents/名称）。
  仅用于受控回放。检索 `probe` 按字节约束 JSON 返回量，未测模型计费。
  `Rehearsal` 的开关只在内存里模拟。不得把用户输入、检索文本、路径名或模拟开关用作宿主鉴权。

### 容量与检索演练

在 `shadow` 参数后加 `--compact-preview`。命令从已校验的快照建立一次性工作副本，尝试把综合稿降到 32 KiB 内。
按正文大小转存普通条目，保留索引和原始版本。固定条目、已复核及带到期日的条目不参加自动转存。
完成后按原顺序逐条回读并比较正文。目标无法达到时查看 `target_met`，禁止把副本覆盖到工作目录。

分类结果仅是关键词线索。提议、历史和不确定信息都不自动成为事实。受控测试可以使用 `supersede`
把同范围内两条已复核版本建立替代关系；继续构建时需传入上一代，才能继承旧版本的排除记录。
离线 `adapters.shadow.Session` 固定宿主、专题与分词器，测量包含来源 ID 的序列化结果，不含宿主原生提示。
仅在会话内去重，需为新一代重新建立会话，不能当作权限服务或计费接口。

候选执行器可显式调用 `adapters.nightly.commit(home, date)`。只对纯容量拒收尝试分流，
仅处理纯新增增量或整稿里的新增非固定条目。原始整批以私有文件保存到 `dreaming/capacity/`，
同一批次可以重复校验。指针随可见条目按需检索，复制时须连同该目录一起保留。
无法容纳指针、改写旧正文或输入漂移时保留现场，必须复核，不能把 pending 计作成功。
正式入口 `dream_commit` 的默认拒收契约不变。此处不提供跨进程宿主鉴权或跨文件事务保证。

### 复核与中断演练

执行 `dreamory shadow-review /private/shadow/<代号>` 可查看待核信息，默认隐藏标题和正文。
仅在私人终端使用 `--interactive` 逐项查看和确认。决定存入新快照，旧快照和原库保留。
复核只决定预演中的放置范围。归档修改要求原文唯一匹配，保留旧版本，无法核对时停止。

离线 `adapters.shadow.BoundSession` 在建立会话时绑定宿主、可读专题、会话和计数器。外部事件不能授权专题。
身份字段缺失或矛盾时不递送。快照损坏或在同一目录中被新版替代后停止递送，使用核对过的最新快照重新建立会话。
在普通问答中排除带有明确建议、引文、旧状态或未确认线索的条目。明确查阅这类材料时，片段带 `context_only` 标记。
这些是启发式规则，仍会漏判。完整原文只供有权的复核者查看。

- Codex 和 Antigravity 的候选入口把响应结构及字符串转义计入片段预算。Hermes 只计补充文本，可排除与原生列表一致的片段。
  宿主另加的规则、动态和原生提示须单独计量。来源 ID 证明片段来自哪一项，不证明陈述真实。
- 默认在当前进程内去重。每轮重新启动的测试程序可显式传入 `state_dir`，指定与快照分离的专用私有目录。
  去重文件只存摘要值，按宿主、会话、版本和授权专题隔离。限制目录访问并纳入清理计划。
  去重只记录候选结果已经生成。进程若在记录成功之后、调用方收到结果之前中断，可能漏发。
- 单来源重放用 `adapters.nightly.replay`。多个来源同一晚用
  `adapters.nightly.replay_batch(上代目录, 日期, {来源名: 暂存目录})` 一次提交全部输入。
  在副本中逐源校验，核对原始输入和索引，全部成功才以一次目录改名交付。保留原输入，用原上代和相同输入重试。
  不同结果争用同一上代时拒绝分叉。发现来源漂移、日志截断或版本冲突时必须重新核对。
- `shadow` 与 `shadow-review` 可传 `--max-bytes`，重放接口可传 `max_bytes`。
  保留文件超限时停止生成新版，命令行报 `snapshot_limit_exceeded`。不删除旧版。
  `storage` 分列已保留的代数与文件大小、临时目录数和临时文件字节。
  限额按调用指定，包含遗留工作副本，不含本次构建峰值、去重目录和文件系统开销。
  进程硬中断可能留下含原文的 `.work-*` 目录。具备内核锁和安全递归清理的平台，在同一任务重试成功后
  仅回收归属匹配、已释放锁且不含独有快照的副本。旧目录、可疑链接、外来文件与输入目录保留待核。

#### 只在私有副本核对历史记录

隔离归档包含 `dreaming/raw/`、早期 `raw/codex/`、采集偏移和已有的订正。
`adapters.history.prepare` 只处理操作者圈定的主会话，按任务开始、最终回答及完成回执逐轮核对。
原始文件和旧订正保留不动。每个确证的匹配只引用对应那一次旧记录，差异另存于 `dreaming/history/`。
无来源、未配齐、中止和未匹配记录均不自动递送。补录视图含真实正文，禁止随代码分发。
详见 [历史核对接口](docs/CORE_API.md#历史核对接口)。

### 单宿主受保护读取与安全回退（v0.4.7，需显式启用）

默认不开启。只在独立、私有、已核对的副本演练。一个库绑定一个宿主和一组专题。
登记不批准任何条目。先用 `shadow-review` 复核具体版本，保留完整父子链。
下例的 `STORE`、`SOURCE` 和 `GEN` 分别指专用版本库、隔离来源和可信的完整最新代号。

```sh
dreamory read-gate "$STORE" enroll --host codex --generation "$GEN" --source-home "$SOURCE" --topic work
dreamory read-gate "$STORE" candidate --host codex --generation "$GEN"
dreamory read-gate "$STORE" status --host codex
# 撤销本宿主全部旧会话，切到当前核准核心。也可以用 stop 停止所有递送。
dreamory read-gate "$STORE" fallback --host codex
```

- 可信启动器必须同时给 `dreamory-hooks` 和 `dreamory-mcp` 传入固定的
  `--read-store "$STORE" --read-host codex --home "$SOURCE"`。不得从提示词、工具参数或记忆正文取权限。
  Codex 的 SessionStart 和 UserPromptSubmit 事件通过 stdin 输入，后者按 prompt 选片段。
  只将读取事件交给此入口。Stop 的原有采集器保留一份。不要并行接通无保护的读取器。
- 读写分开。首次读取提供核准且无时限的核心项。候选模式还可在预算内补充与同源记事正文一致、已获准的 24 小时近况和 7 天内待办，各至多一条。
  按需检索仅查核准核心、已登记专题和本宿主专属项。项目关联不会改变读取权限。详见 [来源核实与接续](docs/CORE_API.md)。
  安全回退只保留核准核心中的普通条目。原始问答、记事、冷库和收件箱未逐条获准，受保护查询和资源均不返回。
  搜不到就留空。命令行 `search`、`trace` 可使用相同绑定，原文追溯在受保护模式关闭。
- Codex 保留原采集时，给受保护 MCP 追加 `--legacy-writer "$OLD_MCP"`。该参数指向旧程序的绝对路径。
  此时只公开检索、拉取和记事。仅把记事转交旧程序，停读时仍可记事。超时须对账，不能自动补写。
  未指定旧程序时，通用 MCP 仍提供本地记事和原文写入。只允许一个正式采集入口。
- 登记时给出 `--source-home` 可监测原综合稿、变更、订正、采集偏移和复核记录。
  正常追加问答和记事允许，登记过的前缀被替换或截短就停读。
  发现变化、版本缺失、身份不符或损坏即停读。更新后的代须重新核对再开启。
  管理状态位于库内 `.read-epoch` 及库旁同名加 `.gate` 的私有目录。两处须匹配，旧库或旧指针都不能单独恢复权限。
- 切换后需重新启动读取进程并新建会话。已进入对话的文本无法追回。本机读者和文件权限须可信，
  摘要用于检错，不能抵御同时篡改库、启动器和外部状态的主体。保留旧系统读写的其他宿主不在该保护范围内。
  未传绑定的旧命令保留原行为，不能作为回退命令。

#### 单来源跨夜更新

旧系统更新综合稿后先停读。`stage` 使用登记过的来源和完整上代号，仅在副本中保留可核验的历史视图、
复核记录和版本未变的原授权。新增、变更和恢复项不自动获批。两边复核记录分叉、订正不符或原文前缀损坏时
保留原件并停读，禁止另起空库绕开撤回。只用相同输入和上代号重试中断的任务。

```sh
dreamory read-gate "$STORE" stage --host codex --generation "$GEN"
# 把本次返回的 generation 作为 NEXT，在私有终端核对差异。阶段结束时仍停读。
dreamory shadow-review "$STORE/$NEXT"
# 只有核准并再核对同一来源后才显式开启，随后换新会话。
dreamory read-gate "$STORE" candidate --host codex --generation "$NEXT" --refresh-source
```

### 版本线索与夜间复核（v0.4.6，隔离预演）

一个条目用来源和标题定位，版本另行核对。改名、派生关系和生效日期由复核者明确提供。
同标题或同文不自动合并。只有原话与条目正文一致、整条证据可核对、来源是用户直接陈述，并且确有决定线索时，
才会标记 `direct_statement`。它仅说明该条原话存在，不能代替审批。

`adapters.shadow_review.revise` 在同一私有目录内建立下一代，保留原库。
下面的变量取自操作者已核对的 `inventory` 结果。示例假设两项版本都在本代，且可以进入同一专题。

```python
from adapters.shadow_review import revise
from core import lineage

current = revise(
    generation,
    {source_id: (source_rev, "topics/project"), note_id: (note_rev, "topics/project")},
    annotations={source_id: (source_rev, {
        "aliases": ["项目简称"],
        "proposed_at": "2026-01-02T09:00:00+08:00",
        "effective_at": "2026-01-03T10:00:00+08:00",
    })},
    dependencies={note_id: (note_rev, {source_id: source_rev})},
)
history = lineage.timeline(current, source_id)
visible = lineage.lookup(current, source_id, agent="codex", topics=["project"])
```

- 别名仅保存规范化摘要，精确匹配多个可见条目时拒绝返回。时间戳必须有时区。未提供的时间保持未知。
  按日期读用 `lookup(..., when="2026-01-04T12:00:00+08:00")`。只有明确的生效时间、替代链和可见范围均满足才返回历史正文。
  时间线默认只列版本、日期、范围和关系。已撤回或被纠正的内容不可通过查历史重新递送。
- 替代关系沿用 `supersede={旧ID: (旧版本, 新ID, 新版本)}`，也支持用上一代对照同标题的版本变化。
  范围须一致。派生关系绑定具体版本，有多个来源时必须全部通过。依赖环、过期版本、来源失效、跨范围传播都无法放行。
  通过同文、同一可核对来源和已声明的依赖追踪影响。未建立关联的自由改写仍需人工辨认。
- 持续使用私有快照库和可信的最新一代。回放不能截短人工复核记录，也不能跳过上代重新授予旧权限。
  恢复时保留最新复核记录和关系，在隔离目录重建、复验再考虑接入。孤立备份无法推断后来发生的撤回。
- `adapters.nightly.replay_batch` 返回 `review`，列出前后版本、理由、待核建议和原快照代号。
  唯一专题线索只作建议。显式传入 `usage={条目ID: 次数}` 表示同一观察窗口内的计数，零次提示考虑归档，一次提示核查频率。
  没有观测就不推测。建议不会自动共享、归档或改写原文。
- `timeout` 按秒限制批次，阶段边界和交付前检查。超时不交付，保留原输入供重试。它不会强制终止阻塞中的系统调用。
  可给 `audit` 传本地列表以区分未启动、失败、有变更和无变更。综合稿按文件摘要比较，条目范围另列。
  发生错误时继续保留当前代，不能通过强制指回旧副本撤销后来的复核。

### 只读概览、递送记录与影响预览（v0.4.7，隔离预演）

在私人终端中设置 `GEN` 为最新快照的完整路径。记录和明细只留本机。默认命令不连接宿主、不启用定时任务、不显示私人原文。

```sh
dreamory shadow-audit "$GEN"
dreamory shadow-audit "$GEN" --html
dreamory shadow-audit "$GEN" --queue
dreamory shadow-audit "$GEN" --entry "$ID"
dreamory shadow-audit "$GEN" --entry "$ID" --action withdraw
dreamory shadow-audit "$GEN" --entry "$ID" --action route --target topics/project
```

- `--html` 将独立只读页面写到标准输出，可保存为本地 HTML。只含统计，不含条目 ID 和会话号。
  `global` 默认对应 Codex、Antigravity 的共享来源，`supplement` 对应 Hermes 补充入口。
  `adapters.audit.overview` 可显式传 `origins`。来源容量、积压和夜间状态不按宿主重复累计。
  采集时间只在操作者提供会话集合 `sessions` 且样本匹配唯一时显示。该时间是线索，不是宿主鉴权。
- 向 `BoundSession` 和 `replay_batch` 显式传同一私有列表 `audit=events` 即可在内存中复核。
  `audit.overview(generation, events)` 统计本代演练。候选响应只能证明程序生成了内容，不能证明真实宿主已接收。
  不记录问题、正文、别名或会话号。被范围拦截的内容只记数量。
- 如需跨进程复验，用 `adapters.audit.save_records(path, events)` 在独立私有目录新建记录文件。
  POSIX 要求父目录仅本人可访问，已有文件拒绝覆盖。使用 `--records 文件` 加载。
  `--topic project`、`--agent codex`、`--since`、`--until` 按专题、宿主和带时区时间筛选。
  列表按生效时间筛选，候选记录按返回时间筛选。精确的匹配原因、数据大小和过滤结果只供本机核对。
  原始来源需 `--entry "$ID" --show-source` 并在私人交互终端中查看，缺失、撤回或不可见时不展示。
- `--action` 支持 `correct`、`withdraw`、`expire`、`restore` 和 `route`。默认只预览。
  另加 `--apply` 后须在终端核对影响范围，按提示输入确认内容。可限制 `--max-bytes`。
  确认绑定条目、快照、版本和输入。仅建立新副本，旧页面不可覆盖已更新的版本。
  误撤回时从最新一代执行 `restore`，恢复为待核后重新核定范围。已发给旧会话的内容不能追溯删除。
- 交互确认不能辨认同一账号背后的不同操作者。不要把文件、参数、记录、模拟的宿主名称或确认摘要当作独立身份凭证。
  记录仍是私人材料，不应上传公共仓库。方法账本晋升与本流程无关。

## 旧式独立适配器快速开始

下列命令用于仍在使用旧式存储的安装。统一库请使用上面的 `setup` 流程。

安装本次 GitHub 发布的指定版本可运行 `pip install "git+https://github.com/wjl3285857571/dreamory.git@v0.4.7"`。安装不会自动迁移数据或开启受保护读取。下方为通用安装示例。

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
