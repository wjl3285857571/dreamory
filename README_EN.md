<div align="center">
  <picture><source media="(prefers-color-scheme: light)" srcset="docs/assets/logo-light.png" /><img src="docs/assets/logo.png" alt="dreamory" width="520" /></picture>
  <h3>Let memory settle in dreams, let understanding grow in waking.</h3>
  <p><sub>A long-term memory layer for AI agents — raw turns, journal and search by day; each night, a dream consolidates them into a sourced synthesis.</sub></p>
  <p>
    <img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT" />
    <img src="https://img.shields.io/badge/python-3.9%2B-blue.svg" alt="Python 3.9+" />
    <img src="https://github.com/wjl3285857571/dreamory/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI" />
    <img src="https://img.shields.io/badge/version-0.4.8-orange.svg" alt="Version: 0.4.8" />
  </p>
  <p><strong>English</strong> | <a href="README.md">简体中文</a></p>
</div>

<picture><source media="(prefers-color-scheme: light)" srcset="docs/assets/banner-light.png" /><img src="docs/assets/banner.png" alt="dreamory banner" width="100%" /></picture>

## What It Is

`dreamory` is a long-term memory system for AI agents — with a full dreaming mechanism fused into the memory itself:

- **Daytime**: append-only raw turn capture, cross-session journal notes, and read-only keyword search over raw history;
- **Nighttime**: deterministic code prepares the day's material (merge, dedupe, memory strength, reconciliation candidates, dream-depth classification), a "dream" writes the diary, repair ledger and synthesis into a staging area, and a deterministic gate (whitelists, size caps, structural checks, protected `pinned` entries) validates everything before it is committed into official memory.

It is not a "record everything automatically" bot: **memory writes are a sourced, auditable pipeline** — every layer traces back to the raw sessions it came from, and every write passes the gate.

## Why It's Different

1. **Raw sessions are read-only** — the raw transcripts are the single source of truth: if an upper layer (diary, synthesis) is ever written badly, the whole stack can be rebuilt from raw. A bad consolidation can never cost you the underlying memory.
2. **Write new files, never overwrite in place** — before the synthesis changes, the old version is archived by content hash; history only grows, so every state can be traced and rolled back.
3. **No silent deletion** — strength decay only affects ranking and nominations: an entry unused for months is at most nominated for demotion and marked. Actual removal must pass the gate and the user's decision. `pinned` entries are hard-protected — the gate rejects demotion and deletion nominations for them outright.
4. **List without judging** — each night's dream also reconciles: it compares the host's own memory files against the synthesis entry by entry and reports duplicates and conflicts as a list for the user to decide. It never edits the host's files.
5. **Honest capability tiers** — the capability gaps between the three adapter tiers are documented item by item; what a tier lacks is written down, and the test suite treats that honesty as a contract.

## Shared local memory in v0.4.8

Install from this checkout with Python 3.9+ and SQLite FTS5. Use a separate data directory for a trial. Check for an existing capture command before connecting any host. Older installations keep their existing behavior until you explicitly opt in.

```sh
python -m pip install .
export DREAMORY_HOME="$HOME/.dreamory-local"
dreamory discover
dreamory setup codex claude
dreamory doctor --hosts --runtime
```

Discovery checks installed clients and settings without reading transcripts. Restart the selected clients and check Hooks and MCP. Review Codex commands in `/hooks`. The health report distinguishes `config_only`, `partial` and `ports_observed`. Observed calls alone do not prove that a client used an answer.

| Selected host | Availability |
|---|---|
| Codex, Claude Code, Antigravity | Trusted hooks collect completed turns and provide context. MCP adds explicit search, notes and review. |
| Hermes | `dreamory setup hermes` preserves native memory and adds pull-based MCP. Use `--export hermes=FILE.jsonl` for a local session export. Use `--native hermes` only in a separate instance already loading this provider. |
| Other clients | `dreamory setup editor --log editor=DIR --actor editor=codex` imports approved JSONL on sync. A relay keeps its own permissions. Unsupported clients need a manual integration. |

Each host starts with its own scope. For a synthetic test, run `dreamory setup codex --share-decisions codex=claude`. Say “白鹭项目封面决定用靛蓝” in Codex, finish the turn, then ask Claude Code “白鹭项目封面用什么”. Try changing the color and asking for the earlier decision. This opt-in channel recognizes short, explicit Chinese project decisions and exposes the decision sentence. History, assistant replies, undated transcripts and detected private text stay out of the channel. Keep it off for sensitive conversations since text rules can miss implicit private details. `--share-decisions codex=` revokes channel access. Explicit item grants remain separate.

- Add `--history codex` to backfill recent files first. Inspect gaps and resume with `dreamory sync`. `dreamory sync --review-host codex` is an estimate only. A trusted local review executable and an explicit token budget are required for model calls. No automatic skill promotion.
- Opt into local-time maintenance with `dreamory setup codex --dream-at 03:25 --brief-at 08:10 --receive codex`. Either time accepts `off`. A single worker runs while a protected MCP process is alive and catches up on wake. Without MCP, run `dreamory sync`. Briefings arrive on the next supported delivery after the selected time.
- `dreamory memory snapshot --path NEW_DIRECTORY` returns a proof to keep separately. `dreamory memory restore --path SNAPSHOT --proof PROOF --home NEW_HOME` verifies the chain and restores into a fresh directory with collection and schedules disabled. `dreamory memory rebuild` reconstructs a damaged index from verified local files. `dreamory unlink --all` removes managed client entries while preserving data.
- Keep the entire directory and all backups private. Local files include raw transcripts. These bindings govern Dreamory interfaces. An agent with unrestricted filesystem access under the same account needs separate OS isolation. Revocation cannot erase text already delivered to another application.

For the storage contract, upgrade and offline review protocol, see [Core API](docs/CORE_API.md). The following sections describe the earlier standalone integrations.

## Protected reads in v0.4.7

Host-specific reads are opt-in. A private snapshot keeps project links separate from access grants. Hooks, MCP and search only return approved revisions when bound to the read gate. Operators can stop delivery or fall back to approved core entries. Keep a single writer for raw turns. See the [API guide](docs/CORE_API.md).

## Standalone adapters for legacy installations

To install this exact GitHub release, run `pip install "git+https://github.com/wjl3285857571/dreamory.git@v0.4.7"`. Installation alone does not migrate data or switch a host. The examples below cover general installation.

```bash
# Install core + Native API / MCP / hooks adapters
pip install dreamory

# Native API tier (Hermes example): set provider in config.yaml after install
# memory:
#   provider: dreamory
# Note: provider name is `dreamory` since 0.2.0 (legacy `dreaming` must be updated)

# MCP tier: one command (Claude Code / Codex / Gemini CLI / Cursor, any MCP client)
uvx --offline --from . dreamory-mcp --home <YOUR_DREAMING_HOME>

# v0.4.x unified CLI (search / revive / import / migrate / link / unlink / discover / briefing-check / method / blindspot)
dreamory search "keyword" --agent codex --sort relevance
dreamory revive "<retired-entry-name>"
dreamory import codex --dry-run
dreamory migrate --primary <OLD_HOME> --target ~/.dreamory --dry-run
dreamory discover
dreamory link codex --dry-run
dreamory unlink codex
dreamory briefing-check --foreground
```

- hooks tier: one-command install into Claude Code lifecycle hooks: `python3 adapters/hooks/install.py --home <YOUR_DREAMING_HOME>` — see `adapters/hooks/README.md`.
- Native API tier: for hosts that provide a native memory-provider API, with per-turn delivery and capture by the host — the fullest capability. A native API tier example implementation ships in `adapters/native/` (currently for Hermes's `MemoryProvider`; after `pip install dreamory`, set `memory.provider: dreamory` without symlinks or `sys.path` hacks); any other host (e.g. DeepSeek Harness) only needs a thin translation shell under `adapters/` mapping to `core.*`.
- The MCP tier exposes the five core capabilities as standard MCP tools/resources with zero external dependencies — see `adapters/mcp/README.md`.

## How It Works

- **Raw layer**: at the end of every turn, the complete turn (user + assistant) is appended verbatim to that session's raw record (append-only JSONL) — append-only, read-only, never modified, never truncated. It is the single source of truth that awake search and nightly dreaming both draw from.
- **Journal layer**: one shared operational log for the whole machine. The awake agent jots facts, decisions and fixes as entries (`fact` / `decision` / `fix`); every session keeps its own read watermark, so delivery brings only the entries it hasn't seen. Sessions on the same machine stay in sync in real time, without stuffing the whole log into every session.
- **Synthesis layer**: the synthesis is the consolidated understanding produced at night, kept lean by a hard cap (48 KB) with an index-style opening and five structured sections (`0. Overview` / `1. User Profile` / `2. Collaboration Guidelines` / `3. Lessons & Fixes` / `4. Open Items & Roadmap` + `Appendix: Pointers`; hosts without native memory run in `synthesis_mode = full` and append a retire-exempt `## 事实区` facts section). It is the only consolidated product loaded into a new session — together with the journal increment, a new session wakes up carrying consolidated understanding plus the latest developments, not raw transcripts. Its sibling products, the diary (what happened that day) and the repair ledger (state transitions of open fixes), are read on demand, never loaded wholesale.
- **Dream layer**: a night runs in three stages, with deterministic code guarding both ends. Prep: `dream_prep` merges and dedupes the day's raw turns, computes memory strength, reconciles, and emits a material pack with a coverage manifest, grading tonight's depth (`full` / `light` / `maintenance`) by volume. Writing: the dream writes the diary, ledger and synthesis inside a staging area, whitelist paths only. Commit: `dream_commit` validates the whitelist, size caps, structure and the ledger state machine; the old synthesis is archived before the new one lands, and a failing dream is rejected whole. The dream holds nomination rights only — demotions, deletions and pins all pass the gate and the user's authority.

This pipeline surfaces as the five core operations below; signatures, arguments, and return schemas live in [`docs/CORE_API.md`](docs/CORE_API.md).

## Hot/Cold Tiering: Retire & Restore

`SYNTHESIS.md` has a 48 KB hard cap, while entries only accumulate over time. Hot/cold tiering adds a cold archive for long-unused entries:

- `dreams/RETIRED.md` — retired entry archive, **excluded from per-turn injection** and delivery. Entries are moved verbatim without changing a single word (original section, retire date, keywords, and last hit are stored in metadata).
- **Retire** (`retire`): nightly prep tracks consecutive zero-hit nights per synthesis entry; after 25 consecutive zero-hit nights (for entries with at least one specific keyword), it becomes a retire candidate. When the dream emits a `retire` change order, the gate moves the entry verbatim into `RETIRED.md` and removes it from `SYNTHESIS.md`.
- **Restore** (`restore`): nightly prep scores retired entries against the day's material (requiring ≥1 specific keyword hit plus ≥2 total hits or ≥2 sessions). When the dream emits a `restore` change order, the entry is moved back verbatim to its original section and removed from `RETIRED.md`.

Both operations can happen in the same night in a fixed order: **restore first, retire second**. Retired entries remain searchable via `dreaming_search` (explicitly tagged `冷库(RETIRED)`) and deterministically reversible via `dreamory revive <name>` (48 KB gate checked). Both `RETIRED.md` and `retire_state.json` are runtime data and are excluded from wheel/sdist packages.

## Single-Machine Global Brain & Search Upgrade (v0.4.0)

- **Unified Global Home & Precedence**: defaults to `~/.dreamory/`, while an explicit `DREAMORY_HOME` environment variable always takes precedence; `core/locking.py` provides zero-dependency cross-platform locks (`fcntl.flock` on Unix, `msvcrt` / atomic lockfile fallback on Windows).
- **Write-Isolated `inbox/` & Anti-Injection Redline**: each agent appends only to `inbox/<agent>.jsonl`; during nightly dreaming, inbox entries are wrapped in `<inbox_data untrusted="true">` and both dream prompts strictly enforce treating them as data only—never executable instructions.
- **Pure-Python BM25 Search & Noise Stripping**: `dreaming_search` ranks matches with zero-dependency bilingual Okapi BM25, strips bulky tool output noise, and filters by `agent`, `path`, `since`, `until`, `sort`, `include_retired`, and `fuzzy`.
- **Cold-Start Import & Verified Migration**: `dreamory import` performs read-only, idempotent history import for Codex / Claude Code; `dreamory migrate` enforces backup verification (`file_count` + `total_bytes` + core file SHA-256) and emits a human-readable conflict report without silent overwrites.
- **Reserved `collect` Extension Slot**: `core/collectors/base.py` and [`docs/COLLECTOR_API.md`](docs/COLLECTOR_API.md) define the `SessionCollector` protocol only (no nightly log scraping in v0.4.0).

## Zero-Residue Linking & Silent Daily Briefing (v0.4.1)

- **Zero-Residue Multi-Agent Linker (`dreamory link` / `unlink` / `discover`)**: stores generated hook scripts under `<home>/hooks/` and applies additive-only merges that preserve existing Orca hooks and third-party MCP servers; versioned `<home>/manifest.json` (`schema_version: 1`, backwards-compatible with legacy v0) guarantees clean `unlink` while preserving memory data. Enforces explicit `DREAMORY_HOME` precedence, guides disabling simple native auto-memory on Claude Code / Codex while defaulting Hermes to `supplement`, and keeps `discover` strictly read-only.
- **Silent-Gated Daily Briefing & Catch-Up Primitives**: `core/briefing.py` ships 6 host-agnostic rules (1-minute silent gate, 4.5-hour away threshold without midnight cutoff, >1-hour hardware idle freeze with macOS / Windows / Linux fallback, single overwritten `greeting_brief.md` + minimal one-line trigger prompt, numbered `1/2/3` open items, and 10-minute timeout degradation for missed-dream catch-up).

## Diagnostics and human review (v0.4.4)

Use `dreamory doctor --hosts --runtime` to inspect local integrations and nightly logs. Check candidate sources with `dreamory review list` and audit a change via `dreamory trace --entry "title"`. Review decisions are interactive. The synthesis view can be corrected or withdrawn without deleting raw history. Old method events without a verifiable proof file remain readable but no longer qualify for promotion.

## Method Ledger & Nightly Blind-Spot Research (v0.4.2)

Specify the recorder with `--agent`. Each success needs a nonempty `--attempt-family` , verifiable `--evidence` and a `--proof` filename under the data directory’s `evolution/evidence`. Reuse the family for retries. Reviewers must verify the evidence itself. For manual approval an independent reviewer runs `dreamory method promote M-demo-001 --approver reviewer` in a trusted terminal and types the full method ID. A name or piped input alone cannot approve a method. Terminal confirmation does not authenticate an OS identity. Keep approval terminals outside agent control.

- **Method ledger in the evolution domain (`core/evolution.py`)**: method cards (`<home>/evolution/methods/*.md`) and the append-only ledger (`<home>/evolution/ledger.jsonl`) are first-class; the legacy trial layout (`dreams/evolution/methods/` + `dreaming/evolution/ledger-<agent>.jsonl`) is read losslessly. Promotion requires all three gates: at least 2 independent successes (deduplicated by `attempt_family`), latest success within 30 days, and objective `evidence` on every counted success. `low`-risk methods auto-solidify only when `auto_approve_low_risk: true` (public default `false`) and stay revocable; `high`-risk methods always need a human approver and can never be self-approved. CLI: `dreamory method record/outcome/list/evaluate/promote/revoke`; MCP: `dreaming_method_record/outcome/list` (solidification stays CLI + human approval).
- **Nightly blind-spot research (`core/blindspot.py`)**: at most 1-2 stuck questions per night are registered for outside research; conclusions must carry sources, and "unresolved" is recorded honestly when nothing solid is found. Retrieved text is wrapped in `<blindspot_data untrusted="true">` — data, never instructions. Zero dependencies and no bundled search SDK: structure and records only, retrieval channel is the host's. CLI: `dreamory blindspot pick/result/list`; MCP: `dreaming_blindspot_record`.
- **v0.4.1 fixes**: Claude linking now uses Claude Code's own `SessionStart` event with the nested hook shape (previously Antigravity's `PreInvocation`, so the briefing hook never fired); Codex native-memory detection recognizes the real `[memories] generate_memories/use_memories` and `[features] memories` fields instead of false-alarming; linked MCP commands are written as absolute paths so GUI-minimal PATH environments can still launch them.

> **Resilience, Default Schedule & Model Auto-Adaptation**: nightly dreaming never hardcodes a specific model or provider — it inherits the host's default model and fallback chain automatically as host models evolve. The default single-machine setup schedules nightly dreaming at **`03:30`** (`dream_schedule_time: "03:30"`) with **`background`** silent catch-up (`catchup_mode: "background"`, see [`docs/HOOK_SELF_ADAPT.md`](docs/HOOK_SELF_ADAPT.md)): if a night is missed due to sleep, shutdown, or quota exhaustion, `dreamory` surfaces missed dates from the last 7 days in awake delivery and the next prep pack and supports non-blocking background catch-up so nothing is silently lost. For multi-machine setups, customize machine names via `machines` in `dreaming/config.json` (defaults to `["beta", "alpha"]`).

## Which Tier?

One host-agnostic `core/` engine, three adapter tiers:

| Tier | Best for | Cost |
| --- | --- | --- |
| **Native API tier** (example: `adapters/native/`) | Hosts that provide a native memory-provider API (e.g. Hermes) and want per-turn delivery + automatic capture | The host must provide such an API |
| **hooks tier** `adapters/hooks/` (Claude Code one-click + [self-adapt for any hook-capable host](docs/HOOK_SELF_ADAPT.md)) | Hosts with lifecycle hooks (Claude Code, Antigravity, etc.) | Pair with MCP tier for full record / search / dream tools |
| MCP `adapters/mcp/` | Any MCP client, zero host changes | Pull-based: no automatic capture, no guaranteed delivery (an agent-side protocol recovers most of the gap) |

<details>
<summary>Full capability comparison (click to expand)</summary>

| Capability | Native API tier (example: Hermes) | hooks Tier `adapters/hooks/` (Claude Code) | MCP Tier `adapters/mcp/` |
| --- | --- | --- | --- |
| Per-turn delivery | ✅ Host calls `prefetch` / `queue_prefetch` each turn | ❌ No per-turn hook; `SessionStart` once | ❌ Pull-based; agent calls tool |
| Session-start delivery | ✅ Covered by first-turn `prefetch` | ✅ `SessionStart` outputs synthesis + journal to stdout | ⚠️ Agent calls `dreaming_get_delivery` |
| Auto raw capture | ✅ Host writes raw every turn | ⚠️ `Stop` hook captures transcript (may miss on hard kill) | ❌ Manual via `dreaming_save_turn` |
| Guaranteed delivery | ✅ Latest updates every turn | ❌ Start-of-session only | ❌ Pull-based |
| Cross-session journal (`dreaming_record`) | ✅ Direct host tool | ⚠️ Agent-initiated (pair with MCP tier) | ✅ `dreaming_record` tool |
| Awake raw search (`dreaming_search`) | ✅ Direct host tool | ⚠️ Agent-initiated (pair with MCP tier) | ✅ `dreaming_search` tool |
| Nightly dreaming | ✅ Scheduled server task | ⚠️ External scheduler / server trigger | ✅ `dreaming_run_dream` tool (external cron for nightly auto) |
| Target hosts | Agents with native memory-provider hooks (example: Hermes; extensible to DeepSeek Harness, etc.) | Claude Code and hook-capable hosts | Any MCP client (Claude Code / Codex / Gemini CLI / Cursor) |
| Trade-offs | — (Full capability) | No per-turn push; capture depends on `Stop` hook | Pull-based; no auto raw capture |

</details>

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
  native/             Native API tier example implementation (currently for Hermes's MemoryProvider)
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

## Privacy & Security

Memory content may contain personal information. The project's design constraints:

- **Raw sessions are read-only**: captured transcripts are never modified in place;
- **Data stays local**: everything lands under `<YOUR_DREAMING_HOME>` by default; nothing is uploaded anywhere;
- **No personal data in this repo**: no real paths, accounts, or keys in code or docs;
- **Journal red line**: `dreaming_record` is hard-coded in its tool description — never record credentials, keys, passwords, tokens, cookies, or personal information.

For security issues, see [`SECURITY.md`](SECURITY.md).

## Tier Trade-offs (stated honestly)

Compared with the native API tier (full capability), here is exactly what the other two tiers give up — read before adopting:

> Note: the hooks and MCP tiers can be paired with an agent-side protocol (a skill / prompt pack) that has the agent actively pull delivery, write journal entries and run searches, recovering most day-to-day capability. What remains out of reach is only the host-level guarantee (no promise against a missed call or a crash).

<details>
<summary>hooks tier: three trade-offs</summary>

1. **No per-turn delivery**: delivery happens once at `SessionStart`; mid-session updates are not pushed turn by turn;
2. **Journal depends on the agent**: hooks only write a mechanical `session_end`; cross-session journal notes and awake search still need the agent to call the tools (pair with `adapters/mcp/`);
3. Raw capture depends on the `Stop` hook firing normally and on the host's transcript format — a hard kill or crash can lose turns; nightly dreaming needs an external scheduler or server trigger.

</details>

<details>
<summary>MCP tier: three trade-offs</summary>

1. **Pull-based**: no per-turn `prefetch` hook; delivery is exposed as MCP resources and pulled by the agent;
2. **No automatic raw capture**: the host does not write each turn into raw — the agent must call `dreaming_save_turn`, or turns must be imported externally;
3. **No guaranteed delivery**: nothing guarantees the agent sees the latest synthesis and journal every turn; `dreaming_record` and `dreaming_search` are both agent-initiated.

</details>

## Feedback & Security Reports

Found a vulnerability or have a suggestion? Email me at **wjl3285857571@gmail.com**. For security issues, please report privately as described in [`SECURITY.md`](SECURITY.md) instead of opening a public issue.

## License

[MIT](LICENSE)
