# Agent Hook 自适配指南（宿主无关）

## v0.4.8 受保护接入

`dreamory setup HOST` 生成含绝对路径和固定宿主的命令。支持的样本为 Codex、Claude Code 和 Antigravity。通过各自的开场、提问、结束事件接入，收件前检查授权目录和会话。仅在核对并信任配置后测试，`dreamory doctor --hosts --runtime` 会区分写入配置和真正收到事件。首次结束只取当前轮，以后从确认过的位置续写。需要历史时显式加 `--history HOST`。

没有标准 Hook 的宿主可选 `--log HOST=DIR` 或封装现有 `core.inbox`，参阅 [采集协议](COLLECTOR_API.md)。同一对话只配一个采集来源。统一库会拒绝未绑定的旧式全文递送和通用写入。以下桥接指南适用于旧式独立部署。

## 旧式桥接

不同 Agent 的生命周期 Hook 协议目前没有行业统一标准（配置文件路径、stdin 字段名、stdout 包装格式、transcript 格式各不相同）。

`dreamory` 不去穷举适配每一个新出现的宿主，而是提供**两个宿主无关的标准 CLI 原语**：

- `dreamory-hooks deliver` —— 计算并返回当前会话应注入的记忆文本
- `dreamory-hooks capture` —— 接收标准 JSON 轮次并去重落盘到 `raw/`

任何支持生命周期 Hook 的 Agent，只要读完本指南，都可以**自行查阅自身宿主的 Hook 规范，写出一个几十行的薄桥接脚本并完成自检**，零等待获得与原生宿主接近的自动递送与自动原文捕获体验（再搭配 MCP 档 `dreamory-mcp` 获得记事 / 检索 / 做梦工具，即为满血形态）。

---

## 已启用单宿主读取保护时

本节只适用于显式登记的隔离读本。后文通用接法面向旧接口，不能与受保护读入口并行启用。
传给程序的宿主、目录和事件由本地可信配置固定。严禁从事件、问句或模型生成的参数中决定权限。

```sh
# 每个事件各注册一次，EVENT 只取 SessionStart 或 UserPromptSubmit。
dreamory-hooks --home "$SOURCE" --read-store "$STORE" --read-host codex --event "$EVENT" --with-rules
# 旧 Stop 采集保持原样。旧程序路径必须是绝对路径。
dreamory-mcp --home "$SOURCE" --read-store "$STORE" --read-host codex --legacy-writer "$OLD_MCP"
```

`session_id` 和 `thread_id` 至少提供一个非空字符串，同时提供时必须相同。
候选开场在预算内递送核准待办、近况和核心。回退只读核准核心。提交问题时按 `prompt` 检索。`--with-rules` 可选，允许在有效会话中无命中时只返回记事提醒。
停读、未知或失效会话不注入记忆。禁止在空结果或失败后调用无保护版本补取。
更改钩子定义后由操作者按宿主要求复核信任。切换或回退后重启读取进程并新建会话。

## 一、给用户的快捷指令（直接发给你的 Agent）

安装 `dreamory` 后，直接把下面这段话发给你正在使用的 Agent（替换 `<YOUR_DREAMING_HOME>` 为独立数据目录，如 `~/.my-agent/dreamory`）：

> 请先阅读 `docs/HOOK_SELF_ADAPT.md`，然后按指南把你自身的生命周期 Hook 桥接到 `dreamory-hooks deliver` 和 `dreamory-hooks capture`（数据目录用 `<YOUR_DREAMING_HOME>`），把 `dreamory-mcp --home <YOUR_DREAMING_HOME>` 配进你的 MCP 配置，把第 5 节的 5 行记事规矩贴进宿主全局规则，并按第 6 节配好默认每日 `03:30` 定时做梦与漏梦后台静默补跑。修改已有配置前先备份、只追加不覆盖原有钩子，完成后跑完指南里的三项自检并汇报结果。

---

## 二、两个宿主无关 CLI 原语契约

### 1. 递送原语：`dreamory-hooks deliver`

```bash
dreamory-hooks deliver --home <YOUR_DREAMING_HOME> --session-id <SESSION_ID> [--with-rules] [--json]
```

- **行为**：按 `on_change` 策略检查 `SYNTHESIS.md`（有更新或本会话首次出现才发），并附带该会话未读的 `journal.jsonl` 增量及近 7 天漏梦提示（若有）。
- **可选参数 `--with-rules`**（默认关闭）：在输出末尾附加精简版「即时记事提醒（dreamory）」（不走去重，即使本轮记忆无更新也会返回）。适合配合 `PreInvocation` 等逐轮钩子使用，提醒模型在完成重要进展、事实变更、拍板决定或排障修复后主动调用 `dreaming_record`。
- **输出**：
  - 默认：直接向 stdout 输出纯文本；若无新内容则输出空（0 字节）。
  - 加 `--json`：向 stdout 输出 `{"text": "..."}`（无新内容时为 `{"text": ""}`），方便桥接脚本按宿主 JSON 协议再包装。
- **退出码**：恒为 `0`，绝不阻塞对话。

### 2. 捕获原语：`dreamory-hooks capture`

```bash
dreamory-hooks capture --home <YOUR_DREAMING_HOME> --session-id <SESSION_ID> [--session-end] [--json]
```

- **stdin 输入**：标准 UTF-8 JSON，支持三种常见形状（任意一种均可）：
  ```json
  {"session_id": "s1", "turns": [{"user": "你好", "assistant": "你好！"}]}
  ```
  或单轮对象 `{"user": "...", "assistant": "..."}`，或纯数组 `[{"user": "...", "assistant": "..."}]`。
  命令行未传 `--session-id` 时会自动从顶层 `session_id` 字段读取。
- **去重语义**：按该会话在 `dreaming/raw/<sid>.jsonl` 中已落盘的 `turn` 条数做偏移，**只写入新增轮次**；同一会话反复触发不会重复写入。
- **可选参数**：
  - `--session-end`：额外写一条幂等机械 `session_end` 标记。
  - `--json`：输出 `{"captured": N}`（本次实际新写入的轮数）。

---

## 三、给 Agent 自己执行的 4 步自适配协议

### 第 1 步：确认宿主自身的 Hook 规范
先查阅你所在宿主的官方 Hook 文档，确认四件事：
1. **事件名**：
   - 递送挂在哪个事件？（优先选“每轮调模型前”，如 `PreInvocation`；若无则退回“会话开场”，如 `SessionStart`）
   - 捕获挂在哪个事件？（通常为“本轮结束 / 会话结束”，如 `Stop`）
2. **输入（stdin）**：宿主传给脚本的 JSON 里，会话 ID 和 transcript 文件路径叫什么字段？
3. **输出（stdout）**：宿主如何接收要注入上下文的文本？（纯文本 stdout，还是特定 JSON 如 `{"injectSteps": [...]}`？）
4. **配置文件路径与结构**：钩子注册在哪个 JSON/YAML 文件里，支持什么超时与合并语义？

### 第 2 步：编写极薄的桥接脚本
在 `<YOUR_DREAMING_HOME>/host_hook.py`（或 `.sh`）里只做两件事：
- **递送事件**：提取 `session_id` → 调 `dreamory-hooks deliver --home <YOUR_DREAMING_HOME> --session-id <SID> --json` → 若 `text` 非空，按宿主协议包装后打印到 stdout；否则打印宿主认可的空响应。
- **捕获事件**：提取 `session_id` 与 transcript 路径 → 按宿主 transcript 格式解析出已完成的 `[{"user": ..., "assistant": ...}]` 列表 → 通过 stdin 喂给 `dreamory-hooks capture --home <YOUR_DREAMING_HOME> --session-id <SID>` → 打印宿主认可的空响应。

**两条安全红线**：
1. **永不阻塞对话**：桥接脚本最外层必须捕获所有异常，失败时静默输出宿主认可的合法空响应并退出 `0`。
2. **数据目录独立**：不同 Agent 必须使用各自的 `--home` 目录，绝不混用同一目录。

### 第 3 步：备份并幂等合并进宿主配置
- 修改宿主 Hook 配置文件前**先留备份**（如 `.bak-YYYYMMDD`）。
- 以**新增独立命名条目**的方式合并进配置，**绝不覆盖或删除用户已有的其他钩子**。
- 强烈建议同时把 `dreamory-mcp --home <YOUR_DREAMING_HOME>` 配进宿主的 MCP 配置，补齐记事（`dreaming_record`）、检索（`dreaming_search`）与做梦（`dreaming_run_dream`）能力。

### 第 4 步：跑完 3 条标准自检

```bash
# 1) 空态安全：递送事件在无记忆文件时不报错、返回合法空响应
echo '<模拟宿主递送事件 stdin JSON>' | <你的桥接脚本> <递送事件>

# 2) 捕获与去重：对同一份真实 transcript 连续跑两次捕获事件，raw 行数第 2 次必须不变
echo '<模拟宿主捕获事件 stdin JSON>' | <你的桥接脚本> <捕获事件>
wc -l <YOUR_DREAMING_HOME>/dreaming/raw/*.jsonl
echo '<模拟宿主捕获事件 stdin JSON>' | <你的桥接脚本> <捕获事件>
wc -l <YOUR_DREAMING_HOME>/dreaming/raw/*.jsonl

# 3) 递送验证：写入一条临时 journal 后再触发递送事件，确认 stdout 包含该内容且格式合法
dreamory-hooks deliver --home <YOUR_DREAMING_HOME> --session-id self-test --json
```

三项全部通过后，向用户汇报已修改的配置文件路径、备份路径与自检结果即可。

---

## 四、用户侧端到端验收（新会话测试提示词）

Agent 完成接入后，**新开一个对话**（让宿主加载新的 MCP 与 Hook 配置），把下面这段提示词直接发给它，30 秒即可完整验收「Hook 自动注入 + MCP 检索 + 跨会话实时通气」三项能力：

```text
新会话记忆验收测试：
1. 不查本地文件，直接告诉我你开场自动收到的长期记忆（SYNTHESIS）里有哪些条目？
2. 调用 MCP 工具 `dreaming_search` 搜一个我们之前聊过的关键词，确认能查到历史对话。
3. 调用 `dreaming_record` 记一条测试日志（type="fact"，text="新会话 MCP+Hooks 验收通过"），并汇报结果。
```

完成后再切回任意已有会话发一条消息，若该会话在下一轮自动收到了 `新会话 MCP+Hooks 验收通过` 这条跨会话动态，即说明 Hook 递送、自动存档与 MCP 工具链已全线打通。

---

## 五、记事生效：贴进宿主全局规则（约 5 行）

外部宿主（Antigravity / Claude Code / Cursor 等）没有原生 `PROMPT_BLOCK`，建议把下面 5 行记事触发规则贴进你的宿主全局规则文件（如 `GEMINI.md`、`CLAUDE.md`），让 Agent 知道什么时候该主动调 `dreaming_record`：

```markdown
何时调用 dreaming_record（一句话记清，绝不记录任何凭证、密钥、密码、token、cookie 或个人信息）：
- daily：生活与工作动态（去了哪、做了什么、哪个项目刚有进展），供近一日跨会话通气，过期不沉淀；
- fact：跨会话需共享的新事实（端口、路径、环境或状态变更）；
- decision：已拍板的决定或方案变更；
- fix：刚修完的问题或排障结论。
```

---

## 六、夜间定时做梦与漏梦自动补跑（默认 `03:30`）

`dreamory` 默认配置（`dreaming/config.json`）约定：
- `dream_schedule_time: "03:30"` —— 单机默认每日凌晨 **03:30** 执行夜间做梦；
- `catchup_mode: "background"` —— 错过定时窗口（如关机或休眠）时，采用**后台静默补跑**，绝不阻塞前台对话。

### 1. 定时触发（优先使用支持休眠补触发的系统调度器）

- **macOS（推荐 `launchd`）**：创建 `~/Library/LaunchAgents/dev.dreamory.nightly.plist`，设 `StartCalendarInterval` 为 `Hour=3, Minute=30`。macOS 会在合盖休眠醒来后自动补触发错过的 `03:30` 任务一次：
  ```xml
  <?xml version="1.0" encoding="UTF-8"?>
  <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
  <plist version="1.0">
  <dict>
    <key>Label</key><string>dev.dreamory.nightly</string>
    <key>ProgramArguments</key>
    <array>
      <string>/bin/sh</string>
      <string>-c</string>
      <string><YOUR_DREAM_RUNNER_CMD> --home <YOUR_DREAMING_HOME></string>
    </array>
    <key>StartCalendarInterval</key>
    <dict><key>Hour</key><integer>3</integer><key>Minute</key><integer>30</integer></dict>
    <key>StandardOutPath</key><string><YOUR_DREAMING_HOME>/dreaming/nightly.log</string>
    <key>StandardErrorPath</key><string><YOUR_DREAMING_HOME>/dreaming/nightly.err</string>
  </dict>
  </plist>
  ```
- **Linux（推荐 `systemd --user` timer）**：设 `OnCalendar=*-*-* 03:30:00` 与 `Persistent=true`（开机自动补跑）；若用传统 `crontab`，可写 `30 3 * * * <YOUR_DREAM_RUNNER_CMD> --home <YOUR_DREAMING_HOME>`。

### 2. 彻底关机后的漏梦后台静默补跑（方式 A）

如果设备在 `03:30` 处于彻底关机状态，系统调度器可能未触发，下次打开 Agent 时 `core.dream.missed_dream_dates(home)` 会返回近 7 天未完成做梦的日期。推荐在桥接脚本的递送钩子中增加轻量后台补跑：

1. 检查 `missed_dream_dates(home)`；为空直接跳过（零开销）。
2. 尝试以非阻塞方式获取文件锁 `<YOUR_DREAMING_HOME>/dreaming/catchup.lock`（拿不到锁说明后台已在补跑，直接跳过）。
3. 以脱离进程（`start_new_session=True` / `nohup ... &`）在后台拉起 `<YOUR_DREAM_RUNNER_CMD>`，按日期顺序补跑漏掉的梦，日志写到 `<YOUR_DREAMING_HOME>/dreaming/catchup.log`。
4. 主钩子进程立刻返回 `0`，**绝不阻塞当前对话**；补跑落盘后，下一轮递送自动带上更新后的综合稿。

### 3. 无头宿主定时做梦的最小写权限配置

部分宿主（如 Antigravity CLI、Claude Code `-p` 无头模式等）在非交互定时任务中默认拦截文件写入，会导致夜间做梦停在 `dream_staging/` 写不进日记或台账。**切勿为此关闭全局沙箱或放宽全盘写权限**，推荐为定时做梦单独配置一份最小权限文件（如 `<YOUR_DREAMING_HOME>/dream_settings.json`），仅放行数据目录与 `dreamory` MCP 工具：

```json
{
  "permissions": {
    "allow": [
      "write_file(<YOUR_DREAMING_HOME>/)",
      "read_file(<YOUR_DREAMING_HOME>/)",
      "edit_file(<YOUR_DREAMING_HOME>/)",
      "call_mcp_tool(dreamory:*)"
    ]
  }
}
```

- **注意目录尾部斜杠**：规则中的目录前缀须以 `/` 结尾（`<YOUR_DREAMING_HOME>/`），以精准限定在该目录子树内，避免误匹配同前缀目录，也不会放权到工作区或其他敏感路径。
- 在定时脚本调用无头宿主命令时显式传入该配置文件（例如 `--settings <YOUR_DREAMING_HOME>/dream_settings.json`，具体参数名以宿主 CLI 文档为准），并验证一次空/测试暂存区写入与 `dream_commit` 落盘即可。
