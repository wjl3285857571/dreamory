<div align="center">
  <img src="docs/assets/logo.png" alt="dreamory" width="520" />
  <h3>让记忆在梦里沉淀，让理解在醒时生长。</h3>
  <p><sub>为 AI Agent 而建的长期记忆层：存原文、记事、检索，每夜以一场梦，整理成有出处的综合理解。</sub></p>
  <p>
    <img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT" />
    <img src="https://img.shields.io/badge/python-3.9%2B-blue.svg" alt="Python 3.9+" />
    <img src="https://img.shields.io/badge/tests-296%20passed-brightgreen.svg" alt="Tests: 296 passed" />
    <img src="https://img.shields.io/badge/version-0.1.0-orange.svg" alt="Version: 0.1.0" />
  </p>
  <p><a href="README_EN.md">English</a> | <strong>简体中文</strong></p>
</div>

<img src="docs/assets/banner.png" alt="dreamory banner" width="100%" />

## 它是什么

`dreamory` 是一个把「长期记忆」做成「夜间做梦」的记忆层：

- **白天**：逐轮捕获对话原文、跨会话记事、醒时按关键词检索原文，把散落的理解沉淀下来；
- **夜间**：由确定性代码把当天素材备料（合并、去重、算强度、对账），一场「梦」据此动笔写日记 / 修复台账 / 综合稿，最后由关卡（白名单 + 硬顶 + 结构体检）把关后才提交进正式记忆。

它不是「自动记录一切的机器人」，而是**把记忆的写入做成有出处的、可审计的流水线**：每一层产物都能回溯到原始会话，每一次写入都经过关卡。

## 为什么不一样

1. **原始会话只读**——原始记录永不修改，所有上层产物都能从它重建。
2. **产物只写新文件，不原地改**——每次改动前先归档，版本只增不毁。
3. **不自动删除记忆**——降权只打标记，删除只能经「提名 → 关卡生效」。
4. **只列不裁**——对账与降权都只给建议，裁决权在使用者。
5. **能力降级如实写**——每一档适配层缺什么就写什么，不夸大。

## 快速开始

```bash
# 安装（core + MCP / hooks 两个适配层）
pip install dreamory

# MCP 档：一条命令拉起（Claude Code / Codex / Gemini CLI / Cursor 等任意 MCP 客户端）
uvx --offline --from . dreaming-mcp --home <YOUR_DREAMING_HOME>
```

- hooks 档：一键安装到 Claude Code 生命周期钩子：`python3 adapters/hooks/install.py --home <YOUR_DREAMING_HOME>`，详见 `adapters/hooks/README.md`。
- 原生记忆提供方档：以 Hermes `MemoryProvider`（`adapters/hermes/`）为参考实现，宿主每轮自动递送与捕获，能力最完整；其他支持外置记忆接口的 Agent（如 DeepSeek Harness 等）只需在 `adapters/` 下新增一层薄翻译壳映射到 `core.*` 即可接入。
- MCP 档把 `core/` 的五个核心能力暴露为标准 MCP 工具/资源，零外部依赖，详见 `adapters/mcp/README.md`。

## 它怎么工作

- **原文层**：每轮对话原文只追加、只读、永不修改，是所有上层产物的源头。
- **记事层**：跨会话共享的通气日志（fact / decision / fix）；每个会话按自己的水位，只取还没看过的增量。
- **综合层**：综合稿是唯一装载进新会话的整合产物——新会话醒来时带走的是整理好的理解，而不是原始流水。
- **做梦层**：夜间备料 → 梦动笔写进暂存区 → 关卡验收后才提交；梦可以提名增删，裁决权不在它手里。做梦还分深浅（full / light / maintenance），按当天的素材量决定这一夜做到多深。

这条流水线对外就是五个核心调用（见下节），签名、参数与返回值见 [`docs/CORE_API.md`](docs/CORE_API.md)。

## 三档怎么选

同一套 `core/` 核心能力，按宿主接入方式分三档：

| 档 | 适合谁 | 代价 |
| --- | --- | --- |
| 原生记忆提供方档 `adapters/hermes/`（参考实现：Hermes） | 宿主支持外置记忆提供方 / 生命周期接口，想要逐轮递送 + 自动捕获的完整能力 | 需要宿主提供对应接口 |
| hooks 档 `adapters/hooks/`（首发 Claude Code） | 带生命周期钩子的宿主 | 只有开场递送；捕获依赖钩子正常触发 |
| MCP 档 `adapters/mcp/` | 任意 MCP 客户端，想零改造接入 | 拉取式：无自动捕获、无保证送达 |

<details>
<summary>完整能力对照表（点开）</summary>

| 能力 | 原生记忆提供方档 `adapters/hermes/`（参考实现：Hermes） | hooks 档 `adapters/hooks/`（首发 Claude Code） | MCP 档 `adapters/mcp/` |
| --- | --- | --- | --- |
| 逐轮递送 | ✅ 宿主每轮自动调 `prefetch`/`queue_prefetch`，综合稿 + 记事增量逐轮注入 | ❌ 无逐轮钩子，仅 `SessionStart` 开场递送一次 | ❌ 拉取式，无逐轮钩子，靠 agent 主动拉取 |
| 开场递送 | ✅ 首轮 `prefetch` 覆盖 | ✅ `SessionStart` 递送综合稿 + 记事增量到 stdout | ⚠️ 靠 agent 首次主动调 `dreaming_get_delivery` |
| 自动原文捕获 | ✅ 宿主每轮自动落 raw | ⚠️ `Stop` 钩子结束捕获（进程强杀/崩溃可能漏轮） | ❌ 无自动，需主动调 `dreaming_save_turn` |
| 保证送达 | ✅ 逐轮递送，每轮都能看到最新 | ❌ 仅开场一次，中途更新不推 | ❌ 不保证，靠主动拉 |
| 跨会话记事（`dreaming_record`） | ✅ 宿主注册工具直通 | ⚠️ 靠 agent 主动写（建议搭配 MCP 档） | ✅ 工具 `dreaming_record`（agent 主动调） |
| 醒时原文检索（`dreaming_search`） | ✅ 宿主注册工具直通 | ⚠️ 靠 agent 主动调（建议搭配 MCP 档） | ✅ 工具 `dreaming_search`（agent 主动调） |
| 夜间做梦 | ✅ 服务端定时任务触发 | ⚠️ 需独立定时任务或服务端触发 | ✅ 工具 `dreaming_run_dream` 服务端独立跑（夜间自动仍需外部调度） |
| 适用宿主 | 支持外置记忆提供方 / 生命周期接口的 Agent（参考实现：Hermes；可扩展至 DeepSeek Harness 等） | Claude Code 等带生命周期钩子的宿主 | 任意 MCP 客户端（Claude Code / Codex / Gemini CLI / Cursor） |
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
  hermes/             Hermes MemoryProvider 薄适配层（宿主原生档）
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

与参考实现（原生记忆提供方档）相比，另两档缺什么在这里一次说清，接入前务必知晓：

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

## 许可证

[MIT](LICENSE)
