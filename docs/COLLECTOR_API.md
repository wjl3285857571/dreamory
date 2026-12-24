# Collector Extension API (`collect` 预留接口文档)

> **状态（v0.4.0）**：仅预留接口定义与数据契约，**本版本不实现任何具体自动采集器**。

## 为什么 v0.4.0 不做每晚自动扒取其他 Agent 日志？

1. **降低脆弱度**：不同宿主 Agent（Codex、Claude Code、Cursor、Hermes 等）的本地会话日志格式随版本演进频繁变动，若内置每晚定时解析器，极易因上游格式微调而静默失效。
2. **极简优先**：v0.4.0 采用「主力 Agent 完整做梦 + 非主力 Agent 通过 `inbox/<agent>.jsonl` 投递关键事实 + 首次接入执行一次 `dreamory import` 冷启动导入」的组合，足以覆盖绝大多数跨 Agent 记忆需求。

## 预留协议定义

接口位于 `core/collectors/base.py`：

```python
@dataclass(frozen=True)
class NormalizedTurn:
    agent_id: str
    session_id: str
    ts: str
    user: str
    assistant: str
    path: str = ""


@runtime_checkable
class SessionCollector(Protocol):
    agent_id: str
    def detect(self) -> bool: ...
    def collect_since(self, since_ts: Optional[str] = None) -> list[NormalizedTurn]: ...
```

## 未来实现红线

1. **严格只读**：任何实现不得修改外部 Agent 的原始日志、SQLite 数据库或配置文件。
2. **过滤工具噪音**：必须在产出 `NormalizedTurn` 前剥离冗长工具输出与终端日志。
3. **不越权触发做梦**：采集产物仅归档进 `<home>/raw/<agent>/` 供检索，不得直接绕过防注入红线修改 `SYNTHESIS.md`。
