# 核心 API

## v0.4.8 统一库

`adapters.index.Library` 向 `core.memory.Archive` 提供标准库 SQLite FTS5 驱动。库只使用指定的本机目录。`Library.create(home, hosts)` 在没有现存库的目录初始化，`Library(home)` 打开已存在的库。管理操作失败抛出异常，宿主读取失败时返回空结果。不要把管理对象直接暴露给模型。

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from adapters.index import Library
from core import inbox

with TemporaryDirectory() as base:
    path = Path(base).resolve()
    book = Library.create(path / "working", ["a", "b"])
    book.configure("a", capture="mcp", share_to=["b"])
    receipt = inbox.record(book, "a", "decision", "银杏项目封面决定用青绿", session="first")
    assert receipt["added"] == 1
    reader = book.reader("b")
    item, = reader.read("银杏 封面", sid="second")
    assert reader.resolve("second", item["ref"])["speaker"] == "note"
    book.configure("a", capture="mcp", share_to=[])
    assert not reader.resolve("second", item["ref"])
    proof = book.snapshot(path / "offline")
    restored = Library.restore(path / "offline", path / "restored", proof)
    assert restored.reader("a").read("银杏")
```

### 谁能读写

- 启动器根据所选宿主绑定 `reader`。调用参数中的名称或项目只用于筛选。原件、生成文本与索引属于本机所有者，不能直接当作每个助手的上下文。文件访问需由系统账户与宿主沙箱另行约束。
- `inbox.record` 保存一句记事，`inbox.turn` 用于唯一的原生或纯 MCP 通道。尽可能提供原消息 `event_id`。无编号便笺或手动整轮按本端、会话、本地日和内容去重，同日同文的不同事件应提供不同编号。`queued` 表示已暂存，尚未发布。`sync` 处理可重试项，冲突留在私有收件目录待检查。
- `reader.read(query, sid=..., source=..., history=..., fuzzy=...)` 按当前权限检索。`raw` 只返回有权查看的发言。`daily` 支持按日期回顾，`recent`、`longterm` 和 `practices` 分别取近况、长期理解和方法。`fuzzy` 使用有限同义词。中文口语识别保守，项目和事件可用明确字段限定。
- `reader.review(sid, ref, action, text=None)` 支持 `read`、`correct`、`withdraw`。引用只绑定本端本会话最近一次结果，发布新版本即失效。只有本端所有的记录可通过此入口订正和撤回。订正后的理解独立保存，不再作原话返回。`deliver` 可用 `defer=True` 暂缓确认，`emit` 复核后写入，成功才记录晨报水位。
- 统一库自动递送按包含协议外壳的 UTF-8 字节数计量。多条普通背景合计至多 512 字节，单个较长片段或整份晨报至多 1024 字节，显式传入的 `limit` 优先。晨报每节最多摘取 48 字并标记省略。预算装不下整份晨报时不确认送达，留待下次补送。宿主在首次预取就附带问题时，优先保留一条相关命中。
- 本机命令 `dreamory memory list` 只列元数据、稳定编号、摘要校验值和仍匹配的可选模型建议。`memory share --id ID --host TARGET --revision DIGEST` 用指定列表替换单条的跨端授权。`revoke` 收回跨端授权，`correct` 从标准输入读取订正的单行正文，`withdraw` 使记录及其衍生失效。私人标记、无主旧来源不可分享。撤回阻断继续检索，历史证据仍在可信文件和既有备份中。

### 恢复与迁移

`library/Raw` 以 UUIDv4 的 22 字符 Base64url 编码定位不可变原件。`edits` 记录订正。`versions` 按发布顺序保存前代摘要和差异。`library.gate` 与本地目录身份绑定，避免直接搬目录误用过期授权。`Daily`、`LongTerm.md`、`Practices.md` 和 `index.sqlite` 可重建，手改派生文件不会成为新的事实。

1. 用 `dreamory memory snapshot --path NEW_BACKUP` 创建独立的已核验版本链。请把输出的 `proof` 与副本分开保管。快照保留历史原文、订正和权限，可能包含撤回前内容。收件冲突和未确认项需先处理。
2. `dreamory memory restore --path NEW_BACKUP --proof PROOF --home NEW_HOME` 只恢复到不存在的独立目录。它保留快照时的范围，旧副本可能包含后来撤销的授权。接入任何助手前先在本机核对变化。会话、运行计划、宿主配置、复核缓存和独立方法账本均不随版本链启动或搬运。
3. 索引损坏或发布中断时，先保留原目录，再运行 `dreamory memory rebuild`。缺失有效原件、版本链或控制依据时维持停读。不要复制旧索引来替代核验。
4. 从 v0.4.7 迁入时，在单独目录准备统一库和所选宿主，执行 `dreamory memory upgrade --path VERIFIED_GENERATION --home NEW_HOME`。只接受已经登记、仍与来源一致的最新 `candidate`。未开放的历史只归所有者，不能由宿主重分配。再次迁入后继代会核对旧项并撤销失效依据。完成核对前保留旧库和旧接入配置，两套写入器不要同时启用。

### 分批复核协议

`dreamory sync --review-host HOST` 先按权限和来源分组估算，缺省不发请求。加 `--review-with /absolute/executable --token-limit N` 才调用操作者信任的本地程序。程序有本机用户权限，必须事先确认其数据去向和计费方式。内建执行器不提供网络沙箱。

每组从标准输入读取一个 JSON 对象，含 `reason`、稳定的 `request_id`、最多六条 `untrusted`（各有 `type` 和截短的 `text`）以及 `max_output_tokens`。程序应将片段视为数据并按请求编号幂等。标准输出返回一个对象，`keep` 是至多两个从零开始的提名下标，`labels` 按顺序各给一个 `daily / decision / fact / fix`，`usage` 含非负整数 `input_tokens` 和 `output_tokens`。成功结果只作本机建议，不更改权限和原话。

估算按序列化输入字节加预留输出执行预算检查，实际消耗取自程序回报，未包含程序自行添加的提示和服务开销。配额耗尽、用量未知、超支、来源变化或非法响应时暂停。核对之后再用 `--resume-review`。夜间本地增量复盘不会自动再次调用该程序。

## 旧式五个核心调用

`core/` 是宿主无关的记忆核心，纯标准库、零外部依赖、零 Hermes 宿主依赖。所有类的
构造函数统一收一个 `home` 参数（`Path | str`），数据落 `<home>/dreaming/` 与
`<home>/dreams/`。所有公开方法**绝不抛异常**——失败被吞进 `<home>/dreaming/dev.log`，
返回值走「空串 / `None` / `{"ok": false}`」兜底。

运行方式（仓库内）：`python -m examples.minimal_demo`。

---

## 1. 存原文 — `core.storage.RawStorage`

逐轮把对话原文（user + assistant，不截断）追加写入
`<home>/dreaming/raw/<safe-stem>.jsonl`，一文件一会话、一行一轮，末尾一条幂等的
`session_end` 行。纯机械持久化，无线程、无 LLM、无处理。

```python
from core.storage import RawStorage

storage = RawStorage(home)

storage.record_turn(session_id, user_content, assistant_content,
                    turn_author=None, messages=None)   # 追加一轮；返回 None（永不抛）
storage.record_session_end(session_id)                 # 追加 session_end；返回轮数或 None
storage.on_switch(new_session_id, reset=False, rewound=False)  # 会话切换重绑；返回 None
```

| 参数 | 说明 |
| --- | --- |
| `session_id` | 会话 id，按 `safe_stem()` 映射成文件名 |
| `user_content` / `assistant_content` | 本轮用户 / 助手原文，全文落盘不截断 |
| `turn_author`（可选） | `{"id","name","is_bot"}` 作者信息 |
| `messages`（可选） | 本轮原始消息列表（只记条数 `n_messages`，不落全文） |

返回值：`record_turn` / `on_switch` 返回 `None`；`record_session_end` 返回写入的轮数
`int`（幂等：同会话重复调用返回 `None`）。

---

## 2. 记事 — `core.journal.Journal`

跨会话通气日志，追加写 `<home>/dreaming/journal.jsonl`（一行一条）。主写通道是
`dreaming_record` 工具，另有机械 `session_end` 条目（只记轮数 + 结束时间，不落正文）。

```python
from core.journal import Journal

journal = Journal(home)

journal.append(session_id, entry_type, text)            # 追加一条；返回时间戳或 None
journal.handle_tool_call(tool_name, args, session_id="") # 路由工具调用；返回 JSON 字符串
journal.record_session_end(session_id, turns)           # 机械 session_end（幂等）；返回 None
journal.deliver(session_id, config)                     # 递送新条目；返回渲染文本或 ""
```

- `entry_type ∈ {"fact", "decision", "fix", "session_end"}`；`text` 一句话事实，**绝不记
  凭证 / 密钥 / 密码 / token / cookie / 个人信息**（红线，写死在工具描述里）。
- `handle_tool_call("dreaming_record", {"type": "fact", "text": "…"}, session_id=…)` 返回
  `{"ok": true, "type": …, "recorded": "<ts>"}` 的 JSON 字符串（宿主硬要求字符串）。
- `deliver` 按每文件水位（`journal_state.json` 的 `offset` / `peer_offset`）递出自上次之后
  的新条目，受 `journal_max_chars`（默认 4000）预算约束，本机在前对端副本在后，自己写的
  条目跳过但仍推进水位；返回 `"## 跨会话动态（journal）\n- [时间] type: text"` 形式文本，
  无新条目返回 `""`。

---

## 3. 取递送 — `core.delivery.SynthesisDelivery` + `Journal.deliver` + `StrengthLedger`

逐轮递送由两部分合成：`SYNTHESIS.md` 综合稿（`SynthesisDelivery`，按哈希水位 +
截断策略）+ 跨会话记事增量（`Journal.deliver`）。Hermes 宿主里由 `prefetch` /
`queue_prefetch` 钩子每轮调用；MCP 档由 agent 主动调 `dreaming_get_delivery` 拉取。

```python
from core.config import load_config
from core.delivery import SynthesisDelivery

delivery = SynthesisDelivery(home)
config, _err = load_config(home)

delivery.queue_prefetch(query, session_id=sid, config=config)  # 后台预热缓存；返回 None
text = delivery.prefetch(query, session_id=sid, config=config)  # 本轮递送综合稿；返回 str
```

- `prefetch` 返回综合稿全文（按 `prefetch_strategy`：`on_change` 首次 / 日期或哈希变化时送，
  否则 `""`；`every_turn` 每轮送）；超 `max_prefetch_chars`（默认 40000）截断并附标记行。
- 综合稿缺失 / 不可读 → 返回 `""` + dev.log，绝不抛。
- 完整「递送」= `"\n\n".join(p for p in (delivery.prefetch(...), journal.deliver(...)) if p)`；
  递送会通过 `core.strength.StrengthLedger` 记「被用」（旁路 `strength.json`，不阻塞递送）。

---

### 历史核对接口

只给 `adapters.history.prepare(copy_home, raw, transcript)` 传入隔离副本、该副本中的原始问答路径
和已独立确认的 Codex 主会话文件。路径使用规范绝对路径。它不自动发现目录，也不改变正式采集器。
通过文件头核对身份，以同一个任务的用户消息、`final_answer` 和相同的完成回执为准。
返回完整、复用、补入、未配对、中止及不完整等计数。行数差不能推算丢失轮数。

`core.history.verify(copy_home, sidecar)` 按已冻结的前缀字节数、摘要、订正和问答出现次数复核，
返回的序列只用于私有核查。后续正常追加不影响已有视图。与源会话再次核对时须重新读取同一原件，
不能仅凭摘要认定说话人或授权。原档有变化时在新的副本重新核对，不覆盖已有历史文件。
`shadow.build` 对旧历史视图拒绝丢失和改写，已核准读取不会自动搜索这些档案。

### 专题、核实和接续（v0.4.7）

生成副本时识别“名称 + 项目”、“项目：名称”和带书名号的专题。可通过 `shadow --project NAME` 重复传入已知英文项目名，下一代默认沿用。Python 接口 `shadow.build(..., projects=[])` 可清空这份额外词表。仅在私有环境传入非敏感标识。使用 `shadow-audit GENERATION --project NAME` 做本地元数据核对。关联表每代重新构建，只有标识与引用。专题、助手或用户的名字都不能授予访问权。明确的亲历或私密标记会阻止进入核心和共享专题，助手专属指明的是条目归属，不证明谁亲身参与。

`shadow-review` 的 `check` 和夜间队列区分原话匹配、重复、冲突、到期与缺少依据。只把本地用户原文完全一致的记录标为匹配，不推定说话者意图。明确改口以同源、完整偏好陈述和严格时间先后为限。同一来源里，旧偏好的原话与后来的“不再”表述都能逐字核实时，即使综合稿还没补上新说法，重建也会暂停旧条目。新说法仍需单独授权。独立历史按已验证的前缀对账，后面追加的本地用户轮次可以参与下一次核对。历史副本、无确证及冲突项不自动共享。

可选的 `adapters.nightly.nominations(directory, origin, date, positions, suggestion)` 仅供本地未登记的隔离副本。positions 是非空日志记录的零基序号列表。模型只能返回相对于列表的至多两个 keep 下标和等长的 labels 数组（daily、decision、fact、fix）。程序复查来源、日期并提取原文。调用者须把结果留在私有工作区，经原有夜间事务生成待核副本。没有默认联网、定时器或新模型依赖。

候选开场只增加正文与同源 daily 记事完全一致且已获准的专题或助手条目。按最新时间最多取一条 24 小时近况和一条 7 天内的待办，优先处理待办。使用“待办：事项”或“未完成：事项”，同名且时间不早于它的“已完成：事项”、“已关闭：事项”或“已取消：事项”会在重建时停止递送。日志有新追加时先暂停补充和旧待办的直接检索，等待重新对账。待办不进入常驻核心，超过七天的待办也不会当作当前待办返回。普通资源、回退和未核准内容均不走此补充路径。

### 受保护的读取（v0.4.7，显式启用）

`core.readgate.enroll(directory, host, topics=(), source=None)` 由本地操作者一次性登记最新代。
`switch(store, host, mode, expected=None, refresh_source=False)` 支持 `candidate`（必须固定完整代号）、`fallback`（仅核准核心）、
`stop`。管理接口校验失败抛出异常，上层必须中止并核实状态。发布新代会先停读。
`Reader(store, host)` 绑定启动时的权限，失败时返回空值，不应重试无保护读路径。
可将同一实例传给 `assemble_delivery(..., reader=reader)`、`RawSearch(home, reader=reader)`
和 `DreamingMCPServer(home, reader=reader)`。宿主和专题由可信启动器设置，查询不具备授权能力。

`stage_source(store, host, expected)` 限已登记单来源。原系统正常追加采集可继续，
控制文件变化须先停读、生成待核代，再由操作者指定该代并传 `refresh_source=True` 核对。
该参数只能与 `candidate` 同用。旧库与副本的审核记录发生分叉时拒绝生成。版本、来源或前缀
异常时保留停读，核实原件后才能继续。对外发送前用 `Reader.emit` 在锁内复验结果所属的授权。

旧版单宿主受保护的 Hook 和 MCP 记忆响应以 UTF-8 字节数保守限制完整序列化大小。默认上限 512 字节，
含协议字段、转义与换行。过大条目整项略过。MCP 受保护检索用 `text` 和可选的 `title`，
不重复传输相同的 `snippet` 和 `entry`。搜索响应超过预算时，先省去正文中已经逐字出现的标题，保留完整正文和归属。请求标识须为整数或字符串，其 JSON 转义后不超过 256 个 ASCII 字符。
此限制与离线 `BoundSession` 可注入的分词计数器不同。
会话收据只记录摘要，按宿主所绑定的私有目录隔离。去重以生成结果为准，无法保证宿主接收。
`shadow.probe`、`lineage.lookup` 只用于未登记库的离线检验；本地人工审核保留独立的私有操作入口。

## 4. 检索 — `core.search.RawSearch`

醒时原文检索（只读，绝不写任何文件、不改任何状态），对应 `dreaming_search` 工具。

```python
from core.search import RawSearch

search = RawSearch(home)

result = search.search(query, since=None, until=None,
                       max_results=20, max_chars=8000)  # 返回 dict
result = search.run(args)                               # 校验参数后返回 dict
search.handle_tool_call("dreaming_search", args)         # 返回 JSON 字符串
```

- `query` 关键词（可多个，空格分隔，全部命中才算，大小写不敏感）；`since` / `until` 时间
  范围（`YYYY-MM-DD` 或带时区 ISO，含边界）。
- 检索四来源：`raw/`、`raw-peer/`（逐轮原文）→ `journal.jsonl`、`journal-peer.jsonl`
  （通气日志），命中按文件顺序返回，双限截断（条数 / 总字符）。
- 返回结构：`{"ok", "source": "原文检索", "query", "since", "until", "hits", "returned",
  "truncated", "results": [{"kind","file","session_id","ts","turn","field","snippet"}, …],
  "note"}`；搜不到如实返回空 `results` + note，**不编造**。

---

## 5. 跑一场梦 — `core.dream`

做梦流水线（备料 → 关卡 → 提交），核心入口：

```python
from core import dream

prep = dream.dream_prep(date=None, home=home)                    # 备料；返回 dict
level = dream.dream_level(home=home, date=None)                  # 今晚级别（只读）；返回 dict
commit = dream.dream_commit(date=None, home=home, protected_names=None)  # 关卡提交；返回 dict
dream.dream_register(home, name, session_id)                      # 登记做梦会话名；返回 dict
```

- `date` 缺省为昨天（`YYYY-MM-DD`）。`dream_prep` 解析当天 raw，合并去重、算保留轮数 / 字符，
  输出「完整梦 / 轻梦 / 旧账维护」分级备料包（含 `dream_levels.json` 记录与晋升 / 降权提名
  参考）；失败返回 `{"ok": false, "errors": [...]}`。
- `dream_commit` 校验暂存区（`diary.md` / `repair.md` / `SYNTHESIS.md` 或增量 `changes.json`），
  白名单拒收清单外文件，按级别验收后搬入正式 `dreams/` 树；任一项不过整单拒收
  （返回 `{"ok": false, "errors": [...]}`）。
- 做梦会话名 → 会话 id 的映射由原生 API 档适配层（`adapters/native/session_map.py`，当前对接 Hermes）写入
  `dreaming/dream_sessions.json`，core 只读这份映射，不碰宿主会话数据库。

## v0.4.2 方法与补盲

- `core.evolution.record_method(home, method_id, title, agent=..., risk=...)` 不覆盖已有卡。新卡 ID 以 `M-` 开始。旧试用卡和流水只读兼容，包含旧 `id/event` 字段。新结果由 `record_outcome` 追加，成功至少传 `ok=True, attempt_family=..., evidence=..., proof=...`。
- `evaluate_promotion` 只评估，不固化。仅有证据、非空尝试族、有效且不晚于评估时刻的成功可计数。两个独立族，最新成功不超过 30 天（含）。配置 `method_min_independent_successes`、`method_max_success_age_days` 只能收紧门槛。
- `promote_method` 默认走人工确认。记录者和流水参与者不可自批，人工需要在可信交互终端核实证据并输入方法 ID。仅低风险且显式配置 `auto_approve_low_risk: true` 时可不传批准人。固化后可用 `revoke_method` 撤销，流水保留。
- `core.blindspot.pick_blindspots(home, date, questions)` 接受 YYYY-MM-DD，每晚最多两个，`blindspot_max_questions` 可降为一个。宿主自行检索，`record_blindspot_result` 记录带来源和结论的 resolved 或 unresolved。原始数据只按资料处理，拼入提示词前用 `render_blindspots_for_dream` 包裹。

## 记忆完整性

- Codex 的 response_item 只接受最终回答和无阶段的兼容消息。连续用户补充合并，跳过指令注入块。Stop 采集保留原文，历史导入仍做搜索清洗。capture 接受完整会话，按会话锁定并核对已存前缀。前缀错位或原始行损坏时停止写入并记录错误，先只读核对，不覆盖历史。
- 无历史开项时可使用做梦提示词中的精确空账。已有开项仍逐项核验，禁止删除。整份综合稿与增量共用索引检查。
- 普通增量夜无综合稿变动时，提交 `{"date":"YYYY-MM-DD","ops":[],"no_change":true}`。备料和收口备料在 dream_input 下保存当日综合稿的 SHA-256 基线。提交时核对现行文件，未备料、内容变化、索引异常、深梦到期或台账丢项均拒收。有效无变更仍写日记、台账和变更单，不重写综合稿。摘要用于比对内容，不能鉴别具有同一目录写权限的操作者。

### 历史补录与夜间执行器

- 补录前按会话人工确认来源、原始时间、重复导入和错配范围。仅在可信本地使用 `core.corrections.install(raw, count, expected, edits)`，其中 expected 是复核时 `fingerprint(text, count)` 返回的前缀摘要。edits 逐项提供原始轮号 first、last（从 1 开始，包含首尾）、来源行 source_line、带时区的 ts 和完整 user、assistant。不可用模型重建缺失原文。不要通过 MCP 暴露写入入口。
- `dreaming/corrections/<会话文件名>.json` 保存独立纠正记录，含私密原文，按原始记忆同等保护。已存在的不同纠正方案拒绝覆盖。文件仅用于本地原文检索和做梦备料，采集及会话计数仍以原始文件为准。新增尾部轮次正常保留。原始前缀不符、记录无法解析或移走纠正文件时，读取原档。摘要不提供身份认证。不会重写已有日记、综合稿或清理别处的重复导入。
- 宿主通过 `adapters.nightly.outputs` 获取所需文件，把 `INSTRUCTIONS` 中的日期占位符替换后提供给生成端。通过 `normalize` 处理结果，仍须执行 dream_commit。首次无开项可填 @EMPTY@，已有台账且无改动可填 @UNCHANGED@。普通增量夜无变更须显式声明，维护夜允许空操作，深梦必须交整份。执行器、核心、提示词配套升级，调度和本机路径留在宿主。

### 只读诊断与原文来源

`dreamory doctor --home <目录>` 输出本地采集、纠正文件、综合稿、最近七天日记覆盖和方法流水可读性。退出码 0 表示已检查项通过，1 表示异常，2 表示资料不足。检查只看文件，不触发联网、做梦、修复或审批，不证明宿主进程正在运行。轮次计数使用纠正后的本地原文视图。

旧的 raw 范围还包括即时记事和投递箱。从 `dreamory search <关键词> --source turns` 仅查对话，取出一条结果的 source_ref，使用同一数据目录运行 `dreamory trace <source_ref>`。默认只返回该字段的定位信息，显式加 `--show-text` 才展示该字段完整原文。引用绑定相对文件位置、当前记录和字段。记录被改写、纠正或移走后旧引用可能失效。引用仅用于核对，不授予新的读取权限，也不证明陈述属实。当前按需扫描原文，尚不从综合稿自动推断引用关系。

### 宿主配置和长期记忆追溯

- `dreamory doctor --hosts` 额外读取接入清单和当前用户已接入的 Claude、Codex 固定配置文件。仅核对 MCP 命令是否存在且可执行、数据目录参数、部分受管钩子是否缺失或重复。未读取 Hermes 配置，不启动宿主，不验证真实进程与定时任务。Python 3.9/3.10 缺少 tomllib 时，Codex 项返回 unknown。
- `dreamory trace --entry "条目标题"` 用当前综合稿中的准确标题查询归档变更单。默认仅列日期、操作和定位信息。linked 指最后一次变更记录中的指针可以定位，fragment 只覆盖最近修改的片段。需要看原话时再用返回的 source_ref 执行 `dreamory trace <source_ref> --show-text`。
- 普通备料为问答字段各提供来源指针。新增或修改条目可在原有 source 之外填写 source_ref、source_kind（statement、quote、inference、unknown）和有明确依据的 valid_until（含当天）。提交端拒绝不存在的显式引用、把助手回答标成用户自述和错误日期。能定位不能证明原话属实，也不能自动区分本人经历与转述。
- unverified 表示没有可核对的明确引用，expired 只依据显式截止日。content_changed 表示现文与变更单不一致，history_conflict 表示无法顺序重放记录。整份重写也可能造成这两种情况。missing_or_changed 表示原始记录已移走或改变。以上情况只提示复核，不自动删除、降权或重写。旧数据不会自动生成引用。

### v0.4.4 运行诊断与人工复核

- `dreamory doctor --runtime` 仅解析最近 64 KiB 的 nightly.log，按最后可识别事件报告状态，超过 36 小时提示过旧。macOS 可另加 `--launch-label <任务标签>` 只读检查该任务是否加载、是否运行、上一次退出状态。非零退出与日记已经补齐可以同时存在。无日志时无法判断，其他调度器不会被自动探测。
- `dreamory review list` 在本机输出条目名、revision、状态及候选引用，支持 `--entry "标题"`。候选来自标题匹配、简单中文偏好句型以及旧会话短标识和日期。session_hints 只是同一会话同一天的线索。conflicts 只标记有限的肯定与否定反转，引用和复杂上下文仍需人工判断。输出包含私人标题，分享前脱敏。
- 先用 `dreamory trace <引用> --show-text` 查看所选原话，再在可信交互终端执行以下操作。每次重新取最新 revision。终端确认防误操作，不提供跨系统身份认证。

```sh
dreamory review link --entry "标题" --revision <版本> --ref <引用>
dreamory review correct --entry "标题" --revision <版本>
dreamory review withdraw --entry "标题" --revision <版本>
dreamory review expire --entry "标题" --revision <版本> --until 2027-01-31
dreamory review restore --entry "标题" --revision <版本>
```

正确用法是将尖括号占位符整体替换为实际值。correct 从终端读取单行订正，expire 截止日当天仍有效。restore 恢复底稿视图，原稿自带的有效期仍然生效。复核记录独立保存在 dreams/reviews.jsonl，包含订正文本，按私人记忆保护。底稿正文改变时旧复核暂停应用，该条在视图中暂时隐藏，等待重新确认。作用范围是综合稿索引、正文检索、MCP 综合稿资源和后续递送。历史日记、反思、原始对话、既有会话上下文和其他来源不会被擦除。此机制不能代替隐私删除。

### 方法证据升级说明

成功事件须附简要说明、非空尝试族，以及数据目录 evolution/evidence 下的脱敏报告文件名。文件名仅用英文字母、数字、点、下划线及短横线，以字母或数字开头，最长 160 个字符。要求普通非链接文件，非空且不超过 10 MiB。记录时保存文件名和内容摘要，晋升前复验。相同内容只计一次，文件缺失、内容改变或仅有旧版说明的事件不能作为新晋升的有效证据。可通过 method evaluate 查看未核验数量。已有固化状态不自动撤销。程序不能证明报告真实、验证过程相互独立，或操作者拥有独立身份。只使用可供核对的报告，不在其中放凭据。
