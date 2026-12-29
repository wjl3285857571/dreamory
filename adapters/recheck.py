"""可选的受限复核。缺省只统计，模型只可选索引和提出标签，不能写正文或授权。"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import tempfile
from collections import defaultdict
from pathlib import Path

from core import catalog, memory, organize, readgate, shadow
from core.locking import file_lock


def local_engine(executable):
    """只接受本机操作者本次指定的独立程序。无 shell、无命令拼接、无继承的密钥。"""
    path = Path(executable).expanduser()
    if not path.is_absolute() or not path.is_file() or path.resolve() != path or not os.access(path, os.X_OK):
        raise ValueError("expected a local executable")

    def call(packet):
        with tempfile.TemporaryDirectory() as temp:
            env = {"HOME": temp, "PATH": os.defpath, "DREAMORY_IN_DREAM": "1", "PYTHONUTF8": "1"}
            with tempfile.TemporaryFile() as result:
                subprocess.run([str(path)], input=shadow._json(packet), stdout=result, check=True,
                               stderr=subprocess.DEVNULL, env=env, cwd=temp, timeout=60)
                result.seek(0)
                data = result.read(16385)
                if len(data) > 16384:
                    raise ValueError("oversized response")
                return json.loads(data)
    return call


def _reason(row):
    reason = ("missing_date" if not row["day"] else row["context"] or
              ("changed" if not row["current"] else ""))
    # 稳定抽样，约百分之一。重启不重新抽取旧记录。
    return reason or ("sample" if not int(row["identity"][:8], 16) % 100 else "")


def _key(row, reason, text):
    return shadow._hash(shadow._json([row["owner"], reason, row["speaker"], row["kind"], text]))


def listing(lib, state, db):
    """仅本机所有者可见。建议须重新匹配有效原件，绝不作为授权、正文或事实来源。"""
    caches = {}
    today = dt.date.today().isoformat()
    fields = ("id", "owner", "agent", "speaker", "kind", "day", "state", "current", "withdrawn", "digest")
    for row in db.execute("SELECT * FROM memory ORDER BY moment DESC,id"):
        item = {k: row[k] for k in fields}
        owner = row["owner"]
        reason = _reason(row)
        if owner in state["hosts"] and reason and not row["private"] and not row["withdrawn"]:
            if owner not in caches:
                path = lib.gate / f"check-{owner}.json"
                caches[owner] = json.loads(readgate._regular(path))["cache"] if path.exists() else {}
            if caches[owner] and catalog.allowed(db, row["id"], owner, today, fetch=lib.fetch):
                key = _key(row, reason, lib.fetch(row)["text"])
                advice = caches[owner].get(key)
                if (isinstance(advice, dict) and type(advice.get("keep")) is bool
                        and advice.get("label") in ("daily", "decision", "fact", "fix")):
                    item["review"] = dict(keep=advice["keep"], label=advice["label"])
        yield item


def _batches(lib, host, cache, report):
    groups, counts = defaultdict(dict), defaultdict(int)
    today = dt.date.today().isoformat()
    with lib.view() as (state, db):
        if host not in state["hosts"]:
            raise ValueError("unselected review source")
        rows = db.execute("SELECT * FROM memory WHERE owner=? ORDER BY moment DESC, identity", (host,))
        for row in rows:
            report["skipped"] += 1
            if (row["withdrawn"] or row["private"] or row["speaker"] not in ("user", "note")
                    or not catalog.allowed(db, row["id"], host, today, fetch=lib.fetch)):
                continue
            reason = _reason(row)
            if not reason:
                continue
            text = lib.fetch(row)["text"]
            if re.search(r"隐私|私人|保密|密码|口令|密钥|令牌|电话|地址|病历|"
                         r"cookie|credential|password|secret|token|private|@|://|\d{8,}", text, re.I):
                continue
            key = _key(row, reason, text)
            report["eligible"] += 1
            report["skipped"] -= 1
            if key in cache:
                report["reused"] += 1
                continue
            kind = row["kind"] if row["kind"] in ("decision", "fix", "fact") else "daily"
            groups[reason][key] = dict(type=kind, text=" ".join(text.split())[:160])
            counts[key] += 1
    batches = []
    for reason, records in groups.items():
        keys = list(records)
        for at in range(0, len(keys), 6):
            group = keys[at:at+6]
            packet = dict(reason=reason, request_id=shadow._hash(shadow._json(group)),
                          untrusted=[records[key] for key in group], max_output_tokens=128)
            size = len(shadow._json(packet))
            report["input_bytes"] += size
            batches.append((group, packet, size + packet["max_output_tokens"]))
    report.update(groups=len(batches), pending=sum(counts.values()),
                  estimated_token_ceiling=sum(b[2] for b in batches))
    return state["generation"], batches, counts


def _check(lib, host, generation):
    with lib.lock():
        head = lib._head()
        return head["generation"] == generation and host in head["hosts"]


def run(lib, host, *, engine=None, limit=0, resume=False):
    """分组前重新筛权限。成功按同源同语境复用，收费未知的中断必须显式恢复。"""
    memory._hosts([host])
    if type(limit) is not int or limit < 0:
        raise ValueError("non-negative token budget required")
    readgate._identity(lib.gate)
    with file_lock(lib.gate / "recheck.lock"):
        path = lib.gate / f"check-{host}.json"
        saved = json.loads(readgate._regular(path)) if os.path.lexists(path) else {}
        cache = saved.setdefault("cache", {})
        report = dict(calls=0, actual_tokens=0, input_bytes=0, eligible=0, skipped=0, reused=0,
                      advice=0, paused="" if resume else saved.get("paused", ""),
                      unmetered=0, lifetime_tokens=saved.get("lifetime_tokens", 0))
        generation, batches, counts = _batches(lib, host, cache, report)

        def checkpoint(reason):
            saved.update(paused=reason, last=dict(report, paused=reason or report["paused"]),
                         lifetime_tokens=report["lifetime_tokens"])
            memory.atomic(path, shadow._json(saved))

        if engine is None or report["paused"]:
            return report
        for keys, packet, reserve in batches:
            if report["actual_tokens"] + reserve > limit:
                report["paused"] = "budget"
                break
            if not _check(lib, host, generation):
                report["paused"] = "source_changed"
                break
            report["calls"] += 1
            checkpoint("unconfirmed")
            measured = False
            try:
                reply = engine(packet)
                if reply.get("status") == "quota":
                    report["paused"] = "quota"
                usage = reply["usage"]
                amounts = [usage["input_tokens"], usage["output_tokens"]]
                if any(type(v) is not int or v < 0 for v in amounts):
                    raise ValueError("bad usage")
                measured = True
                report["actual_tokens"] += sum(amounts)
                report["lifetime_tokens"] += sum(amounts)
                if not _check(lib, host, generation):
                    report["paused"] = "source_changed"
                elif sum(amounts) > reserve or amounts[1] > packet["max_output_tokens"]:
                    report["paused"] = "overrun"
                if not report["paused"]:
                    selection = {k: v for k, v in reply.items() if k != "usage"}
                    chosen = dict(organize.extract(packet["untrusted"], selection))
                    for i, key in enumerate(keys):
                        cache[key] = dict(label=selection["labels"][i], keep=i in chosen)
                        report["pending"] -= counts[key]
                    report["advice"] += len(chosen)
            except (subprocess.SubprocessError, *memory.FAILURES):
                report["paused"] = report["paused"] or ("invalid_result" if measured else "unknown_cost")
                if not measured:
                    report["unmetered"] += 1
            checkpoint(report["paused"])
            if report["paused"]:
                break
        # 本次预算不足不发请求，下一次给足预算即可继续。
        checkpoint("" if report["paused"] == "budget" else report["paused"])
        return report
