# dreaming hooks 适配层（首发 Claude Code `SessionStart` / `Stop`）

> v0.4.8 统一库用 `dreamory setup codex claude antigravity` 选择要接入的宿主，按需删去未选名称。受信任的宿主命令带固定 `--memory-host`。`doctor --hosts` 显示观察到的入口，接入后请用虚构问题核对实际递送。下文仅适用于旧式独立适配器。

把 `core/` 的开场递送与结束捕获能力接到 **Claude Code 生命周期钩子**上。本适配层是
**薄壳**：只做钩子协议翻译，业务逻辑全部委托 `core.*`，零外部依赖（纯标准库）、零
Hermes 宿主依赖（不 `import agent.*`）。

- `SessionStart` 钩子 → 开场递送综合稿（`SYNTHESIS.md`）+ 跨会话通气日志增量（journal）
  到 stdout，Claude Code 会把 stdout 纯文本加入上下文。委托 `core.delivery` /
  `core.journal` / `core.strength`。
- `Stop` 钩子 → 结束捕获：解析宿主 transcript 的本会话新增轮次，把原文落盘到
  `dreaming/raw/<session>.jsonl` 并写机械 `session_end`。委托 `core.storage` /
  `core.journal`；同一会话多次触发不重复写同一轮。

## 任意支持 Hook 的 Agent 自适配（宿主无关原语）

对于 Claude Code 之外的任意支持生命周期 Hook 的 Agent，`dreamory-hooks` 额外提供两个
**宿主无关的标准 CLI 原语**：

```bash
# 1) 递送原语：输出当前会话应注入的记忆文本（无更新输出空；加 --json 输出 {"text":"..."}）
dreamory-hooks deliver --home <YOUR_DREAMING_HOME> --session-id <SESSION_ID> [--json]

# 2) 捕获原语：从 stdin 读取标准 JSON 轮次并去重落盘
echo '{"session_id":"s1","turns":[{"user":"hi","assistant":"hello"}]}' \
  | dreamory-hooks capture --home <YOUR_DREAMING_HOME> [--session-end] [--json]
```

完整 4 步自适配协议与给 Agent 的快捷指令见 [`docs/HOOK_SELF_ADAPT.md`](../../docs/HOOK_SELF_ADAPT.md)。

## 一键安装 / 卸载（Claude Code）

```bash
# 安装（写入 ~/.claude/settings.json；数据目录缺省走 DREAMING_HOME 环境变量）
python3 adapters/hooks/install.py

# 把数据目录写死进钩子命令（--home 优先于 DREAMING_HOME）
python3 adapters/hooks/install.py --home <YOUR_DREAMING_HOME>

# 指定 settings.json 路径 + 预演（不落盘）
python3 adapters/hooks/install.py --settings <PATH_TO_SETTINGS_JSON> --home <YOUR_DREAMING_HOME> --dry-run

# 精准卸载（只移除 dreaming 写入的钩子，保留其他配置与其他钩子）
python3 adapters/hooks/install.py --uninstall --settings <PATH_TO_SETTINGS_JSON>
```

安装脚本是**幂等合并**：只增改 `hooks.SessionStart` 与 `hooks.Stop` 两条 dreaming 钩子，
**绝不覆盖用户已有的其他配置项与其他钩子**；重复安装不会重复写；卸载只精准移除
dreaming 写入的条目。

## 写入的配置片段（脱敏示例）

安装后 `settings.json` 会多出如下结构（路径均脱敏占位）：

```json
{
  "hooks": {
    "SessionStart": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "<PYTHON> <PATH_TO_REPO>/adapters/hooks/__main__.py --home <YOUR_DREAMING_HOME>",
            "timeout": 60
          }
        ]
      }
    ],
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "<PYTHON> <PATH_TO_REPO>/adapters/hooks/__main__.py --home <YOUR_DREAMING_HOME>",
            "timeout": 60
          }
        ]
      }
    ]
  }
}
```

`<PYTHON>` 是安装脚本运行时用的解释器绝对路径；`<PATH_TO_REPO>` 是本仓库绝对路径。
钩子命令实际写入的是你机器上的真实路径，**脚本源码与这份文档不含任何真实个人路径**。

## ⚠️ 能力降级说明（如实，务必知晓）

与 Hermes 宿主内的 dreaming provider 相比，hooks 适配层有以下能力降级，不藏不夸大：

1. **逐轮递送没有**：只在 `SessionStart` 开场递送一次，会话中途综合稿或跨会话记事更新
   **不会自动逐轮推送**。综合稿的递送受 `on_change` 策略约束（内容没变就不重复递）；
   跨会话记事按水位去重，只在开场把「上次之后新增」的条目递一次。
2. **记事靠 agent 主动写**：hooks 仅在结束时写机械 `session_end`（只含轮数与时间，
   不含对话正文）。跨会话事实/决定/修复记事（`dreaming_record`）与醒时检索
   （`dreaming_search`）**仍需 agent 主动调用工具**——建议搭配 `adapters/mcp/` 的 MCP
   工具一起用。
3. **原文捕获依赖 `Stop` 钩子正常触发与宿主 transcript 格式**：进程强杀/崩溃可能漏轮；
   transcript 格式随 Claude Code 版本演进，轮次切分是「尽力而为」的文本抽取（跳过
   tool_use / tool_result / thinking，只保留 text 块），可能不是逐字等同 Hermes 的
   `sync_turn` 语义。
4. **无宿主内嵌回调**：没有 Hermes 的 `on_pre_compress` / `on_session_switch` 等价回调
   （压缩/切会话时不做特殊处理）。
5. **夜间做梦需独立触发**：hooks 不做梦；夜间做梦需独立定时任务，或用 `adapters/mcp/`
   的 `dreaming_run_dream` 工具 / `python -m plugin.dream` 服务端跑。

## 卸载步骤

1. 一键卸载：`python3 adapters/hooks/install.py --uninstall --settings <PATH_TO_SETTINGS_JSON>`。
   只移除 dreaming 写入的钩子条目，你已有的其他配置与其他钩子原样保留。
2. 手动清理（可选）：确认 `settings.json` 里不再有指向 `adapters/hooks/__main__.py`
   的命令行；如曾 `--home` 写死过数据目录，钩子落盘的数据在 `<YOUR_DREAMING_HOME>/dreaming/`
   与 `<YOUR_DREAMING_HOME>/dreams/`，这些是记忆数据，**卸载不会删除**，请自行决定是否保留。

## 常见故障排查

| 症状 | 可能原因 | 处理 |
|---|---|---|
| 开场看不到综合稿/记事 | `SYNTHESIS.md` 不存在、`DREAMING_HOME` 未设或 `--home` 指错 | 确认数据目录下 `dreams/SYNTHESIS.md` 存在；确认 `DREAMING_HOME` 或 `--home` 指向数据根目录 |
| 结束没落原文 | `Stop` 钩子未触发（被强杀/崩溃）、`transcript_path` 读不到 | 检查 `settings.json` 钩子命令可手动跑通；确认 transcript 文件存在 |
| 报 `No module named 'core'` | 钩子命令的 Python 解释器找不到仓库根 | 重新安装（命令已把 `__main__.py` 绝对路径与引导逻辑写死，一般不会出现；若仓库被移动，重跑 install 更新路径） |
| 权限错误 / settings.json 写不进去 | 目录无写权限 | 确认 `~/.claude/` 目录存在且有写权限；或改用 `--settings` 指定可写路径 |
| 同一会话重复写了多轮 | 理论上不会（按 raw 文件已有 turn 数去重）；若发生说明 raw 文件被外部改过 | 检查 `<home>/dreaming/raw/<session>.jsonl` 是否被外部工具重写 |
| 钩子跑得很慢 / 被 kill | `SessionStart` 默认 timeout 60s，纯本地文件读应毫秒级 | 确认数据目录在本地磁盘、非网络挂载 |

所有失败都是**静默安全降级**：核心调用吞掉异常（写 `dev.log`），钩子进程仍以 exit 0
退出，不会阻断 Claude Code 会话。
