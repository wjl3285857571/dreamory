# 核心 API（五个核心调用）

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
