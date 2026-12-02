<div align="center">
  <img src="docs/assets/logo.png" alt="dreamory" width="520" />
  <h3>Let memory settle in dreams, let understanding grow in waking.</h3>
  <p><sub>A long-term memory layer for AI agents — raw turns, journal and search by day; each night, a dream consolidates them into a sourced synthesis.</sub></p>
  <p>
    <img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT" />
    <img src="https://img.shields.io/badge/python-3.9%2B-blue.svg" alt="Python 3.9+" />
    <img src="https://img.shields.io/badge/tests-296%20passed-brightgreen.svg" alt="Tests: 296 passed" />
    <img src="https://img.shields.io/badge/version-0.1.0-orange.svg" alt="Version: 0.1.0" />
  </p>
  <p><strong>English</strong> | <a href="README.md">简体中文</a></p>
</div>

<img src="docs/assets/banner.png" alt="dreamory banner" width="100%" />

## Three Adapter Tiers

A single host-agnostic `core/` engine exposed across three adapter tiers, with trade-offs documented honestly:

| Capability | Native Provider `adapters/hermes/` (Ref: Hermes) | hooks Tier `adapters/hooks/` (Claude Code) | MCP Tier `adapters/mcp/` |
| --- | --- | --- | --- |
| Per-turn delivery | ✅ Host calls `prefetch` / `queue_prefetch` each turn | ❌ No per-turn hook; `SessionStart` once | ❌ Pull-based; agent calls tool |
| Session-start delivery | ✅ Covered by first-turn `prefetch` | ✅ `SessionStart` outputs synthesis + journal to stdout | ⚠️ Agent calls `dreaming_get_delivery` |
| Auto raw capture | ✅ Host writes raw every turn | ⚠️ `Stop` hook captures transcript (may miss on hard kill) | ❌ Manual via `dreaming_save_turn` |
| Guaranteed delivery | ✅ Latest updates every turn | ❌ Start-of-session only | ❌ Pull-based |
| Cross-session journal (`dreaming_record`) | ✅ Direct host tool | ⚠️ Agent-initiated (pair with MCP tier) | ✅ `dreaming_record` tool |
| Awake raw search (`dreaming_search`) | ✅ Direct host tool | ⚠️ Agent-initiated (pair with MCP tier) | ✅ `dreaming_search` tool |
| Nightly dreaming | ✅ Scheduled server task | ⚠️ External scheduler / server trigger | ✅ `dreaming_run_dream` tool (external cron for nightly auto) |
| Target hosts | Agents with native memory-provider hooks (Ref: Hermes; extensible to DeepSeek Harness, etc.) | Claude Code and hook-capable hosts | Any MCP client (Claude Code / Codex / Gemini CLI / Cursor) |
| Trade-offs | — (Full capability) | No per-turn push; capture depends on `Stop` hook | Pull-based; no auto raw capture |

See [`docs/CORE_API.md`](docs/CORE_API.md) for signatures, arguments, and return schemas of the five core operations.

## How It Works

- **Daytime**: Append-only raw turn capture, cross-session journal notes, and read-only keyword search over raw history.
- **Nighttime**: Deterministic `dream_prep` merges/dedupes turns, computes memory strength & reconciliation candidates, and classifies dream depth (`full` / `light` / `maintenance`). An LLM writes to a staging directory (`dream_staging/`), and deterministic `dream_commit` validates whitelists, size caps, index-to-body integrity, protected (`pinned`) entries, and repair ledger state transitions before committing.

## Core Design Principles

1. **Raw sessions are read-only** — original transcripts are never modified; all upper layers can be rebuilt from them.
2. **Write new files, never overwrite in place** — previous `SYNTHESIS.md` versions are archived before modification.
3. **No silent deletion** — low-strength entries are only nominated for demotion (`demote` marks without deleting).
4. **List without judging** — reconciliation and demotion nominate candidates; the user keeps final authority.
5. **Honest capability tiers** — adapter limitations are explicitly documented.

## Installation & Quickstart

```bash
# 0) Install core + MCP / hooks adapters
pip install dreamory

# 1) MCP tier (Claude Code / Codex / Gemini CLI / Cursor)
uvx --offline --from . dreaming-mcp --home <YOUR_DREAMING_HOME>

# 2) hooks tier (Claude Code SessionStart / Stop)
python3 adapters/hooks/install.py --home <YOUR_DREAMING_HOME>

# 3) Native MemoryProvider tier (Hermes reference in adapters/hermes/plugin.yaml)
```

## Five Core Operations

| Operation | Purpose | Core Entry | MCP Tool |
| --- | --- | --- | --- |
| Save turn | Append full user/assistant turn to raw JSONL | `core.storage.RawStorage` | `dreaming_save_turn` |
| Record note | Cross-session operational note (`fact` / `decision` / `fix`) | `core.journal.Journal` | `dreaming_record` |
| Get delivery | Deliver `SYNTHESIS.md` + unseen journal entries | `core.delivery.SynthesisDelivery` | `dreaming_get_delivery` |
| Search raw | Read-only keyword search across raw & journal | `core.search.RawSearch` | `dreaming_search` |
| Run dream | Nightly pipeline (`dream_prep` → staging → `dream_commit`) | `core.dream` | `dreaming_run_dream` |

## Repository Layout

```
core/                 Host-agnostic core (zero external deps, stdlib only)
  config.py           Private config (<home>/dreaming/config.json)
  storage.py          Append-only raw turn capture
  delivery.py         SYNTHESIS delivery (on_change / every_turn)
  journal.py          Cross-session journal + per-session watermarks
  search.py           Read-only awake keyword search
  strength.py         Memory strength ledger & promotion/demotion nominations
  reconcile.py        Read-only host memory reconciliation
  dream.py            Three-stage dream pipeline (prep -> staging -> commit)
adapters/
  hermes/             Native MemoryProvider reference adapter
  mcp/                Stdio JSON-RPC 2.0 MCP server
  hooks/              SessionStart / Stop lifecycle hooks
examples/
  minimal_demo.py     Minimal save -> deliver -> search demo
  nightly_dream_demo.py  Offline nightly dream pipeline demo (prep -> stage -> commit)
tests/                Contract & regression test suite
docs/                 Architecture & Core API docs
```

## Development & Tests

```bash
# Run full test suite
pytest tests/ -q

# Run minimal daytime demo
python -m examples.minimal_demo

# Run nightly dream pipeline demo
python -m examples.nightly_dream_demo
```

## License

[MIT](LICENSE)
