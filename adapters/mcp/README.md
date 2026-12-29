# dreaming MCP 适配层

> v0.4.8 统一库优先使用 `dreamory setup`。固定 `--memory-host` 的 MCP 只提供授权查询、记事、按需递送与本会话短引用订正。仅当 MCP 是唯一采集入口时提供整轮保存。用户可以撤回自己记录的条目，宿主无法通过工具调用授予跨端权限。下文描述旧式独立适配器。

把 `core/` 的五个核心能力暴露为标准 MCP 工具与资源，可在 Claude Code / Codex /
Gemini CLI / Cursor 等任意 MCP 客户端里用一条命令拉起。本适配层是**薄壳**：只做
MCP 协议（stdio JSON-RPC 2.0）翻译，业务逻辑全部委托 `core.*`，零外部依赖
（纯标准库）、零 Hermes 宿主依赖。

## 一条命令拉起

```bash
uvx --offline --from . dreaming-mcp --home <YOUR_DREAMING_HOME>
# 或直接用模块入口（无需构建，等价）：
python -m adapters.mcp --home <YOUR_DREAMING_HOME>
```

`--home` 是 dreaming 数据根目录（内含 `dreaming/` 与 `dreams/` 两棵目录）；缺省时
依次取环境变量 `DREAMING_HOME` → `HERMES_HOME` → `~/.hermes`。**不写死任何真实个人
路径。**

## 暴露的能力

| 能力 | 形态 | 名称 | 委托 |
|---|---|---|---|
| 存原文 | 工具 | `dreaming_save_turn` | `core.storage.RawStorage` |
| 记事 | 工具 | `dreaming_record` | `core.journal.Journal` |
| 取递送 | 资源 + 工具 | `dreaming://synthesis` / `dreaming://journal`、`dreaming_get_delivery` | `core.delivery` + `core.journal` + `core.strength` |
| 检索 | 工具 | `dreaming_search` | `core.search.RawSearch`（只读） |
| 跑一场梦 | 工具 | `dreaming_run_dream` | `core.dream`（服务端独立跑 prep/commit） |
| 方法卡 | 工具 | `dreaming_method_record` / `dreaming_method_outcome` / `dreaming_method_list` | `core.evolution` |
| 查卡点 | 工具 | `dreaming_blindspot_record` | `core.blindspot` |

建卡提供 id、title、agent。记录成功须用布尔值 `ok: true`，附非空 evidence、attempt_family 和 evolution/evidence 内的 proof 文件名。MCP 不提供晋升工具。补盲先传 date 和 questions，回填时传同一 date、返回的 id 和 status。resolved 另需 conclusion 及字符串数组 sources。检索由宿主在权限内完成。

## 四大客户端配置片段（可直接粘贴，均脱敏）

> 所有路径用 `<YOUR_DREAMING_HOME>` 占位，替换成你自己的数据目录；不含任何真实
> 个人路径或个人内容。

### 1. Claude Code

```bash
# ~/.claude.json 的 mcpServers 段（或 claude mcp add）
claude mcp add dreaming \
    -- uvx --offline --from /path/to/dreamory dreaming-mcp \
    --home <YOUR_DREAMING_HOME>
```

### 2. Codex（OpenAI）

```toml
# ~/.codex/config.toml
[mcp_servers.dreaming]
command = "uvx"
args = ["--offline", "--from", "/path/to/dreamory", "dreaming-mcp", "--home", "<YOUR_DREAMING_HOME>"]
```

### 3. Gemini CLI

```json
// ~/.gemini/settings.json 的 mcpServers 段
{
  "mcpServers": {
    "dreaming": {
      "command": "uvx",
      "args": ["--offline", "--from", "/path/to/dreamory",
               "dreaming-mcp", "--home", "<YOUR_DREAMING_HOME>"]
    }
  }
}
```

### 4. Cursor

```json
// Cursor Settings → MCP → Add new MCP server（.cursor/mcp.json）
{
  "mcpServers": {
    "dreaming": {
      "command": "uvx",
      "args": ["--offline", "--from", "/path/to/dreamory",
               "dreaming-mcp", "--home", "<YOUR_DREAMING_HOME>"]
    }
  }
}
```

## ⚠️ 能力降级说明（三条，务必知晓）

本 MCP 适配层与 Hermes 宿主内的 dreaming provider 相比，有三条**如实的能力降级**：

1. **拉取式**：没有逐轮 `prefetch` 钩子。递送靠 MCP 资源暴露（`dreaming://synthesis`、
   `dreaming://journal`）+ agent 主动调用 `dreaming_get_delivery` 拉取，服务端不会
   每轮自动把综合稿/通气日志推进对话上下文。
2. **无自动原文捕获**：宿主不会在每轮结束自动把原文写入 raw。需要 agent 主动调用
   `dreaming_save_turn` 存档，或外部导入 raw 文件。
3. **无保证送达**：不保证每轮对话自动看到最新综合稿与跨会话通气日志。记事
   （`dreaming_record`）与检索（`dreaming_search`）都靠 agent 主动调用工具。

因此，接入 MCP 客户端时，请把「存原文」「取递送」「记事」「检索」当成**可主动调用的
工具**，而不是被动的自动记忆——它不会在后台替你把话说进去、把稿子递进来。
