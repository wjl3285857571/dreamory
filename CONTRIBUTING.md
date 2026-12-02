# 贡献指南

感谢考虑为 `dreaming` 做贡献。这个仓库很小、很专注：`core/` 是宿主无关的记忆核心，
`adapters/` 是三档薄适配层，改动时请尽量保持这份「薄」——业务逻辑放 `core/`，适配层只做协议翻译。

## 开发环境

```bash
git clone <仓库地址>
cd dreamory
python3 -m venv .venv && source .venv/bin/activate
pip install -e . pytest        # core/ 零外部依赖；pytest 只用于跑测试
```

`core/` 零外部依赖、零宿主依赖（纯标准库），可在任何 Python ≥ 3.9 环境独立 `import core`。
`adapters/native/`（原生 API 档示例实现，当前对接 Hermes `MemoryProvider`）依赖宿主 `agent.memory_provider`，不在 wheel 内、只在源码分发。

## 跑测试

```bash
pytest tests/ -q            # 全部契约测试
pytest tests/test_core_boundary.py -v   # 单测某文件
```

测试覆盖核心业务、架构边界（core 零宿主依赖）、三档适配层端到端、打包分发验收。改代码前先
跑一遍基线，改动后再跑一遍，**不许改测试或放宽断言让失败变绿**。

## 代码风格

- 中文注释与 docstring；公开 API 写清「参数 / 返回值 / 不抛异常」三件事。
- `core/` 的公开方法**绝不抛异常**：失败吞进 `dev.log`，返回「空串 / `None` / `{"ok": false}`」兜底。
- 保持 `core/` 只依赖标准库；新增依赖要说明理由，否则不引入。
- 不写死真实路径、密钥、账号；示例里用 `<YOUR_DREAMING_HOME>` 之类占位。

## 提 PR 流程

1. 从 `main` 开分支，一个 PR 只做一件事。
2. 写清改动说明 + 测试证据（跑过哪些命令、真实输出）。
3. 按 PR 模板做红线自查（无真实路径 / 无凭证 / 无个人信息 / 私有同步层不进包）。
4. CI（多 Python 版本跑 `pytest tests/ -q`）全绿后再请求 review。

## Commit 规范

用 Conventional Commits，一个提交只做一件事：

```
feat(core): 新增 xxx
fix(mcp): 修复 yyy
docs: 补 README 三档对照表
test: 修正公开版断言口径
chore(ci): 加 Python 3.12
```
