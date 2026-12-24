"""Safe migration to the unified global dreamory home (``~/.dreamory/``).

Hard guarantees (Muse review gates):
1. Backup verification gate: before modifying or switching anything, create a
   full backup of every source directory and verify ``file_count``,
   ``total_bytes``, and SHA-256 of core files (``SYNTHESIS.md``, ``DREAM.md``,
   ``strength.json``). Any mismatch aborts migration immediately.
2. Multi-source merge (e.g., primary + Codex):
   - Deduplicate ``raw/`` and ``journal.jsonl`` by content hash.
   - Detect conflicting ``###`` synthesis entries across sources and NEVER
     silently overwrite them; emit a human-readable conflict report Markdown
     file for explicit user review.
3. Zero external dependencies (standard library only).
"""

from __future__ import annotations

import datetime
import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any, Iterable, Optional

from .inbox import append_inbox, safe_agent_name
from .storage import safe_stem

CORE_VERIFY_RELPATHS = (
    "dreams/SYNTHESIS.md",
    "dreams/DREAM.md",
    "dreams/strength.json",
)

_H2_RE = re.compile(r"^## (?!#)(.+?)\s*$")
_H3_RE = re.compile(r"^### (?!#)(.+?)\s*$")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def dir_stats(root: Path) -> tuple[int, int]:
    """Return ``(file_count, total_bytes)`` across all regular files under ``root``."""
    count = 0
    total = 0
    if not root.is_dir():
        return 0, 0
    for p in root.rglob("*"):
        if p.is_file() and not p.is_symlink():
            count += 1
            total += p.stat().st_size
    return count, total


def verify_backup(src: Path | str, backup: Path | str) -> dict[str, Any]:
    """Verify backup integrity via file count, total byte size, and core file SHA-256."""
    src_p = Path(src)
    bak_p = Path(backup)
    src_count, src_bytes = dir_stats(src_p)
    bak_count, bak_bytes = dir_stats(bak_p)
    errors: list[str] = []
    if src_count != bak_count:
        errors.append(f"file_count mismatch: src={src_count} vs backup={bak_count}")
    if src_bytes != bak_bytes:
        errors.append(f"total_bytes mismatch: src={src_bytes} vs backup={bak_bytes}")

    core_checks: dict[str, bool] = {}
    for rel in CORE_VERIFY_RELPATHS:
        s_file = src_p / rel
        b_file = bak_p / rel
        if s_file.is_file():
            if not b_file.is_file():
                core_checks[rel] = False
                errors.append(f"core file missing in backup: {rel}")
            else:
                same = _sha256(s_file) == _sha256(b_file)
                core_checks[rel] = same
                if not same:
                    errors.append(f"core file SHA-256 mismatch: {rel}")

    return {
        "ok": len(errors) == 0,
        "src": str(src_p),
        "backup": str(bak_p),
        "file_count": src_count,
        "backup_file_count": bak_count,
        "total_bytes": src_bytes,
        "backup_total_bytes": bak_bytes,
        "core_checks": core_checks,
        "errors": errors,
    }


def _parse_synthesis_entries(syn_path: Path) -> dict[str, dict[str, str]]:
    """Parse ``###`` entries from SYNTHESIS.md -> ``{name: {"section": ..., "body": ...}}``."""
    entries: dict[str, dict[str, str]] = {}
    if not syn_path.is_file():
        return entries
    lines = syn_path.read_text(encoding="utf-8", errors="replace").splitlines()
    n = len(lines)
    i = 0
    while i < n:
        m2 = _H2_RE.match(lines[i])
        if not m2:
            i += 1
            continue
        section = m2.group(1).strip()
        sec_end = i + 1
        while sec_end < n and not _H2_RE.match(lines[sec_end]):
            sec_end += 1
        if section == "索引":
            i = sec_end
            continue
        h3_pos = [k for k in range(i + 1, sec_end) if _H3_RE.match(lines[k])]
        for idx_p, start in enumerate(h3_pos):
            end = h3_pos[idx_p + 1] if idx_p + 1 < len(h3_pos) else sec_end
            name = _H3_RE.match(lines[start]).group(1).strip()  # type: ignore[union-attr]
            body = "\n".join(lines[start + 1:end]).strip()
            entries[name] = {"section": section, "body": body}
        i = sec_end
    return entries


def _render_conflict_report(
    conflicts: list[dict[str, Any]],
    primary_src: Path,
    target_home: Path,
) -> str:
    today = datetime.date.today().isoformat()
    lines = [
        f"# dreamory 迁移合并冲突报告（{today}）",
        "",
        f"- 主源目录：`{primary_src}`",
        f"- 目标目录：`{target_home}`",
        f"- 冲突条目总数：{len(conflicts)}",
        "",
        "> **红线提示**：以下条目在多个来源目录中存在内容不一致，系统**未做静默覆盖**。"
        "请人工确认保留版本后，再决定是否同步写入主综合稿。",
        "",
    ]
    for idx, c in enumerate(conflicts, start=1):
        lines.extend([
            f"## 冲突 {idx}：{c['name']}（来源：`{c['source_agent']}`）",
            "",
            f"- 主源分节：`{c['primary_section']}`",
            f"- 合并源分节：`{c['secondary_section']}`",
            "",
            "### 主源正文（已保留）",
            c["primary_body"] or "（空）",
            "",
            f"### 合并源正文（来自 `{c['source_agent']}`，待人工裁决）",
            c["secondary_body"] or "（空）",
            "",
        ])
    return "\n".join(lines).rstrip() + "\n"


def _merge_jsonl_dedup(src_file: Path, dst_file: Path, *, agent: str = "") -> tuple[int, int]:
    """Merge JSONL records from ``src_file`` into ``dst_file`` with content-hash dedup.
    Returns ``(added, skipped)``."""
    if not src_file.is_file():
        return 0, 0
    seen: set[str] = set()
    if dst_file.is_file():
        for raw in dst_file.read_text(encoding="utf-8", errors="replace").splitlines():
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                continue
            key = hashlib.sha256(
                f"{obj.get('ts','')}|{obj.get('type','')}|{obj.get('text','')}|{obj.get('user','')}|{obj.get('assistant','')}".encode("utf-8")
            ).hexdigest()
            seen.add(key)

    added = 0
    skipped = 0
    to_append: list[str] = []
    for raw in src_file.read_text(encoding="utf-8", errors="replace").splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        key = hashlib.sha256(
            f"{obj.get('ts','')}|{obj.get('type','')}|{obj.get('text','')}|{obj.get('user','')}|{obj.get('assistant','')}".encode("utf-8")
        ).hexdigest()
        if key in seen:
            skipped += 1
            continue
        seen.add(key)
        if agent and not obj.get("agent"):
            obj["agent"] = safe_agent_name(agent)
        to_append.append(json.dumps(obj, ensure_ascii=False))
        added += 1

    if to_append:
        dst_file.parent.mkdir(parents=True, exist_ok=True)
        with dst_file.open("a", encoding="utf-8") as fh:
            for line in to_append:
                fh.write(line + "\n")
    return added, skipped


def _simulate_jsonl_dedup(
    src_file: Path,
    existing_keys: set[str],
) -> tuple[int, int]:
    """Read-only simulation of JSONL deduplication against ``existing_keys``."""
    if not src_file.is_file():
        return 0, 0
    seen = set(existing_keys)
    added = 0
    skipped = 0
    for raw in src_file.read_text(encoding="utf-8", errors="replace").splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        key = hashlib.sha256(
            f"{obj.get('ts','')}|{obj.get('type','')}|{obj.get('text','')}|{obj.get('user','')}|{obj.get('assistant','')}".encode("utf-8")
        ).hexdigest()
        if key in seen:
            skipped += 1
            continue
        seen.add(key)
        added += 1
    return added, skipped


def _file_mtime_iso(path: Path) -> str:
    try:
        return datetime.datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds")
    except OSError:
        return ""


def _render_dry_run_report(
    *,
    primary: Path,
    target: Path,
    planned_backup: Path,
    precheck: dict[str, Any],
    merge_stats: dict[str, dict[str, int]],
    conflicts: list[dict[str, Any]],
    candidate_entries: list[dict[str, str]],
) -> str:
    today = datetime.date.today().isoformat()
    lines = [
        f"# dreamory 迁移预演（dry-run）与冲突报告（{today}）",
        "",
        "> **只读预演声明**：本次仅执行 `dry-run` 只读扫描，**未创建目标目录、未执行真实迁移、未修改任何源目录或配置文件**。",
        "",
        "## 一、备份对账预检（Pre-check）",
        "",
        f"- 主源目录：`{primary}`",
        f"  - 文件总数：`{precheck['primary']['file_count']}`",
        f"  - 总字节数：`{precheck['primary']['total_bytes']:,}` B",
        f"  - 计划备份路径：`{planned_backup}`",
        f"  - 核心文件 SHA-256 基线：",
    ]
    for rel, digest in precheck["primary"]["core_sha256"].items():
        lines.append(f"    - `{rel}`: `{digest[:16]}…`")
    if not precheck["primary"]["core_sha256"]:
        lines.append("    - （无匹配核心文件）")
    for agent_name, info in precheck["extras"].items():
        lines.extend([
            f"- 合并源目录（`{agent_name}`）：`{info['path']}`",
            f"  - 文件总数：`{info['file_count']}`",
            f"  - 总字节数：`{info['total_bytes']:,}` B",
        ])
    lines.extend([
        f"- 计划目标目录：`{target}`（存在性：`{'已存在' if target.exists() else '尚未创建'}`）",
        "",
        "## 二、去重与合并预演统计",
        "",
        "| 来源 Agent | raw 新增条数 | raw 去重跳过 | journal 新增条数 | journal 去重跳过 |",
        "|---|---:|---:|---:|---:|",
    ])
    for agent_name, st in merge_stats.items():
        lines.append(
            f"| `{agent_name}` | {st['raw_added']} | {st['raw_skipped']} | "
            f"{st['journal_added']} | {st['journal_skipped']} |"
        )
    if not merge_stats:
        lines.append("| （无额外合并源） | 0 | 0 | 0 | 0 |")

    lines.extend([
        "",
        f"## 三、SYNTHESIS 冲突条目（共 {len(conflicts)} 条 · 严禁静默裁决）",
        "",
    ])
    if not conflicts:
        lines.append("未检测到同名条目正文冲突（0 冲突）。")
    else:
        for idx, c in enumerate(conflicts, start=1):
            lines.extend([
                f"### 冲突 {idx}：{c['name']}（来源：`{c['source_agent']}`）",
                "",
                f"- 主源分节：`{c['primary_section']}`（文件修改时间：`{c.get('primary_mtime') or '未知'}`）",
                f"- 合并源分节：`{c['secondary_section']}`（文件修改时间：`{c.get('secondary_mtime') or '未知'}`）",
                "",
                "#### 主源原文",
                c["primary_body"] or "（空）",
                "",
                f"#### 合并源原文（来自 `{c['source_agent']}`）",
                c["secondary_body"] or "（空）",
                "",
            ])

    if candidate_entries:
        lines.extend([
            f"## 四、无冲突的新增候选条目（共 {len(candidate_entries)} 条，真实迁移时将写入对应 inbox 待审）",
            "",
        ])
        for cand in candidate_entries:
            lines.append(f"- [`{cand['source_agent']}` · {cand['section']}] **{cand['name']}**")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def migrate_home(
    primary_src: Path | str,
    target_home: Path | str,
    *,
    extra_sources: Optional[Iterable[tuple[str, Path | str]]] = None,
    backup_root: Optional[Path | str] = None,
    conflict_report_dir: Optional[Path | str] = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Migrate ``primary_src`` (and optional ``extra_sources`` like ``[("codex", path)]``)
    into ``target_home`` with full backup verification and non-silent conflict reporting.
    """
    primary = Path(primary_src).expanduser()
    target = Path(target_home).expanduser()
    if not primary.is_dir():
        return {"ok": False, "error": f"主源目录不存在: {primary}"}

    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    bak_base = Path(backup_root).expanduser() if backup_root else primary.parent
    primary_backup = bak_base / f"{primary.name}.bak-v033-{stamp}"

    extra_list = [(safe_agent_name(a), Path(p).expanduser()) for a, p in (extra_sources or ())]
    for agent_name, p in extra_list:
        if not p.is_dir():
            return {"ok": False, "error": f"合并源目录不存在 ({agent_name}): {p}"}

    if dry_run:
        p_count, p_bytes = dir_stats(primary)
        p_core_sha: dict[str, str] = {}
        for rel in CORE_VERIFY_RELPATHS:
            sf = primary / rel
            if sf.is_file():
                p_core_sha[rel] = _sha256(sf)
        extras_precheck: dict[str, dict[str, Any]] = {}
        for agent_name, ep in extra_list:
            ec, eb = dir_stats(ep)
            extras_precheck[agent_name] = {
                "path": str(ep),
                "file_count": ec,
                "total_bytes": eb,
            }
        precheck = {
            "primary": {
                "path": str(primary),
                "file_count": p_count,
                "total_bytes": p_bytes,
                "core_sha256": p_core_sha,
            },
            "extras": extras_precheck,
        }
        p_syn_path = primary / "dreams" / "SYNTHESIS.md"
        p_syn_mtime = _file_mtime_iso(p_syn_path)
        primary_entries = _parse_synthesis_entries(p_syn_path)
        sim_merge_stats: dict[str, dict[str, int]] = {}
        sim_conflicts: list[dict[str, Any]] = []
        sim_candidates: list[dict[str, str]] = []

        for agent_name, extra_path in extra_list:
            added_raw = 0
            skipped_raw = 0
            for src_raw_dir in (extra_path / "dreaming" / "raw", extra_path / "raw"):
                if not src_raw_dir.is_dir():
                    continue
                for rf in sorted(src_raw_dir.rglob("*.jsonl")):
                    a, s = _simulate_jsonl_dedup(rf, set())
                    added_raw += a
                    skipped_raw += s
            extra_journal = extra_path / "dreaming" / "journal.jsonl"
            added_journal, skipped_journal = _simulate_jsonl_dedup(extra_journal, set())
            sim_merge_stats[agent_name] = {
                "raw_added": added_raw,
                "raw_skipped": skipped_raw,
                "journal_added": added_journal,
                "journal_skipped": skipped_journal,
            }
            e_syn_path = extra_path / "dreams" / "SYNTHESIS.md"
            e_syn_mtime = _file_mtime_iso(e_syn_path)
            extra_entries = _parse_synthesis_entries(e_syn_path)
            for name, sec_info in extra_entries.items():
                if name in primary_entries:
                    if primary_entries[name]["body"].strip() != sec_info["body"].strip():
                        sim_conflicts.append({
                            "name": name,
                            "source_agent": agent_name,
                            "primary_section": primary_entries[name]["section"],
                            "secondary_section": sec_info["section"],
                            "primary_mtime": p_syn_mtime,
                            "secondary_mtime": e_syn_mtime,
                            "primary_body": primary_entries[name]["body"],
                            "secondary_body": sec_info["body"],
                        })
                else:
                    sim_candidates.append({
                        "name": name,
                        "source_agent": agent_name,
                        "section": sec_info["section"],
                    })

        dry_report_path: Optional[str] = None
        if conflict_report_dir:
            report_dir = Path(conflict_report_dir).expanduser()
            report_dir.mkdir(parents=True, exist_ok=True)
            today = datetime.date.today().isoformat()
            rpath = report_dir / f"migration-dryrun-report-{today}.md"
            rpath.write_text(
                _render_dry_run_report(
                    primary=primary,
                    target=target,
                    planned_backup=primary_backup,
                    precheck=precheck,
                    merge_stats=sim_merge_stats,
                    conflicts=sim_conflicts,
                    candidate_entries=sim_candidates,
                ),
                encoding="utf-8",
            )
            dry_report_path = str(rpath)

        return {
            "ok": True,
            "dry_run": True,
            "primary_src": str(primary),
            "target_home": str(target),
            "planned_backup": str(primary_backup),
            "primary_file_count": p_count,
            "primary_total_bytes": p_bytes,
            "backup_precheck": precheck,
            "extra_sources": [(a, str(p)) for a, p in extra_list],
            "merge_stats": sim_merge_stats,
            "has_conflicts": len(sim_conflicts) > 0,
            "conflict_count": len(sim_conflicts),
            "conflicts": sim_conflicts,
            "candidate_entries": sim_candidates,
            "conflict_report": dry_report_path,
        }

    # 1. Full backup of primary + verification gate
    shutil.copytree(primary, primary_backup)
    primary_verify = verify_backup(primary, primary_backup)
    if not primary_verify["ok"]:
        return {
            "ok": False,
            "error": "主目录备份对账校验失败，已中止迁移",
            "backup_verification": primary_verify,
        }

    extra_backups: dict[str, dict[str, Any]] = {}
    for agent_name, extra_path in extra_list:
        ebak = bak_base / f"{extra_path.name}-{agent_name}.bak-v033-{stamp}"
        shutil.copytree(extra_path, ebak)
        ev = verify_backup(extra_path, ebak)
        extra_backups[agent_name] = ev
        if not ev["ok"]:
            return {
                "ok": False,
                "error": f"合并源 ({agent_name}) 备份对账校验失败，已中止迁移",
                "backup_verification": ev,
            }

    # 2. Copy primary into target_home (merge dirs if target already exists)
    shutil.copytree(primary, target, dirs_exist_ok=True)
    # Update config workspace path if present
    cfg_file = target / "dreaming" / "config.json"
    if cfg_file.is_file():
        try:
            cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
            if isinstance(cfg, dict):
                cfg["workspace"] = str(target / "dreams")
                cfg_file.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except (json.JSONDecodeError, OSError):
            pass

    # 3. Merge extra_sources with dedup + non-silent synthesis conflict detection
    primary_entries = _parse_synthesis_entries(target / "dreams" / "SYNTHESIS.md")
    conflicts: list[dict[str, Any]] = []
    merge_stats: dict[str, dict[str, int]] = {}

    for agent_name, extra_path in extra_list:
        added_raw = 0
        skipped_raw = 0
        # 3a. Merge raw/*.jsonl into <target>/raw/<agent>/
        for src_raw_dir in (extra_path / "dreaming" / "raw", extra_path / "raw"):
            if not src_raw_dir.is_dir():
                continue
            for rf in sorted(src_raw_dir.rglob("*.jsonl")):
                dst_rf = target / "raw" / agent_name / f"{safe_stem(rf.stem)}.jsonl"
                a, s = _merge_jsonl_dedup(rf, dst_rf, agent=agent_name)
                added_raw += a
                skipped_raw += s

        # 3b. Merge journal.jsonl into inbox/<agent>.jsonl (dedup)
        added_journal = 0
        skipped_journal = 0
        extra_journal = extra_path / "dreaming" / "journal.jsonl"
        if extra_journal.is_file():
            dst_inbox = target / "inbox" / f"{agent_name}.jsonl"
            added_journal, skipped_journal = _merge_jsonl_dedup(
                extra_journal, dst_inbox, agent=agent_name
            )

        # 3c. Detect SYNTHESIS.md conflicts (NEVER silently overwrite)
        extra_entries = _parse_synthesis_entries(extra_path / "dreams" / "SYNTHESIS.md")
        for name, sec_info in extra_entries.items():
            if name in primary_entries:
                if primary_entries[name]["body"].strip() != sec_info["body"].strip():
                    conflicts.append({
                        "name": name,
                        "source_agent": agent_name,
                        "primary_section": primary_entries[name]["section"],
                        "secondary_section": sec_info["section"],
                        "primary_body": primary_entries[name]["body"],
                        "secondary_body": sec_info["body"],
                    })
            else:
                # Non-conflicting extra entry -> record into agent inbox for next dream review
                append_inbox(
                    target,
                    agent_name,
                    "fact",
                    f"[迁移候选条目·{sec_info['section']}] {name}: {sec_info['body'][:240]}",
                )

        merge_stats[agent_name] = {
            "raw_added": added_raw,
            "raw_skipped": skipped_raw,
            "journal_added": added_journal,
            "journal_skipped": skipped_journal,
        }

    conflict_report_path: Optional[str] = None
    if conflicts:
        report_dir = Path(conflict_report_dir).expanduser() if conflict_report_dir else target
        report_dir.mkdir(parents=True, exist_ok=True)
        today = datetime.date.today().isoformat()
        rpath = report_dir / f"migration-conflict-report-{today}.md"
        rpath.write_text(_render_conflict_report(conflicts, primary, target), encoding="utf-8")
        conflict_report_path = str(rpath)

    return {
        "ok": True,
        "dry_run": False,
        "primary_src": str(primary),
        "target_home": str(target),
        "backup_verification": primary_verify,
        "extra_backups": extra_backups,
        "merge_stats": merge_stats,
        "has_conflicts": len(conflicts) > 0,
        "conflict_count": len(conflicts),
        "conflict_report": conflict_report_path,
        "conflicts": conflicts,
    }
