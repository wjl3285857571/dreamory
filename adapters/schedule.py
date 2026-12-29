"""按需唤醒的一套本机维护任务。扫描、后台补录与明确授权后的增量维护共用一把锁。"""
from __future__ import annotations

import datetime as dt
import json
import os
import plistlib
import re
import threading
import subprocess
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from adapters.index import Library
from core import briefing, dream, importer, inbox, memory, readgate, shadow
from core.locking import file_lock


def recommend(home):
    """只读可见的日历触发时刻，不加载任务，也不保存任务名或命令。"""
    occupied = set()
    unreadable = 0
    for path in (Path.home() / "Library/LaunchAgents").glob("*.plist"):
        try:
            value = plistlib.loads(readgate._regular(path)).get("StartCalendarInterval", [])
            for item in value if isinstance(value, list) else [value]:
                hour, minute = item.get("Hour"), item.get("Minute", 0)
                if type(minute) is int and 0 <= minute < 60:
                    for h in range(24) if hour is None else [hour]:
                        if type(h) is int and 0 <= h < 24:
                            occupied.add(h * 60 + minute)
        except (OSError, ValueError, TypeError, AttributeError, plistlib.InvalidFileException):
            unreadable += 1

    def suggest(base):
        for delta in range(0, 121, 15):
            t = base + delta
            if all(abs(t - n) >= 15 for n in occupied):
                return f"{t // 60:02d}:{t % 60:02d}"
        return None

    return dict(enabled=False, timezone=dt.datetime.now().astimezone().tzname(),
                visible_slots=len(occupied), unreadable=unreadable, checked="user_launch_agents",
                dream=suggest(3 * 60 + 10), brief=suggest(8 * 60 + 10))


def _load(path, default):
    if not os.path.lexists(path):
        return default
    data = json.loads(readgate._regular(path))
    if not isinstance(data, dict):
        raise ValueError("invalid checkpoint")
    return data


def status(lib):
    reviews = {p.stem[6:]: _load(p, {}).get("last", {}) for p in lib.gate.glob("check-*.json")}
    return dict(plan=briefing.plan(lib), reviews=reviews, night=_load(lib.gate / "night.json", {}).get("last", {}),
                last_brief=briefing.last_brief(lib).get("day"),
                sync=_load(lib.gate / "progress.json", {}).get("last", {}))


def plan_options(plan, hosts, *, dream=None, brief=None, receiver=None):
    options = plan.copy()
    for field, value in (("dream", dream), ("brief", brief)):
        if value is not None:
            if value != "off" and (not isinstance(value, str) or not re.fullmatch(
                    r"(?:[01]\d|2[0-3]):[0-5]\d", value)):
                raise ValueError("expected HH:MM or off")
            options[field] = "" if value == "off" else value
    if receiver is not None:
        options["receiver"] = receiver
    if (receiver is not None or options["brief"]) and options["receiver"] not in hosts:
        raise ValueError("choose an active recipient")
    if not options["brief"]:
        options["receiver"] = ""
    return options


def configure(lib, *, dream=None, brief=None, receiver=None):
    with lib.lock():
        options = plan_options(briefing.plan(lib), lib._head()["hosts"], dream=dream, brief=brief,
                               receiver=receiver)
        memory.atomic(lib.gate / "plan.json", shadow._json(options))
        return options


def _night(lib, now):
    start = briefing.plan(lib)["dream"]
    if not start:
        return dict(enabled=False, processed=0)
    # 凌晨未到设定时刻时只补前一轮，休眠多天不需要逐日空跑。
    delay = 1 if now.strftime("%H:%M") >= start else 2
    through = (now.date() - dt.timedelta(days=delay)).isoformat()
    return dict(enabled=True, **dream.review_increment(lib, through))


def tick(lib, *, now=None):
    readgate._identity(lib.gate)
    with file_lock(lib.gate / "maintenance.lock"):
        return _night(lib, briefing._now_dt(now))


def _increment(lib, batch):
    if not 1 <= batch <= 1000:
        raise ValueError("invalid batch")
    intake = inbox.drain(lib)
    checkpoint = lib.gate / "progress.json"
    done = _load(checkpoint, {}).get("files", {})
    gaps, pending, scanned, added = {}, [], 0, intake["added"]
    with lib.lock():
        profiles = lib._head().get("profiles", {})
    for host, profile in profiles.items():
        if not profile.get("history"):
            continue
        failures = gaps.setdefault(host, {})
        for path, stamp in importer.session_files(host, profile["source"], failures):
            key = shadow._hash(shadow._json([host, profile.get("actor"), str(path)]))
            if done.get(key, {}).get("stamp") == stamp:
                for reason, n in done[key].get("gaps", {}).items():
                    failures[reason] = failures.get(reason, 0) + n
                continue
            # 同一故障文件降到本轮队尾，不能挡住其他来源的首次补录。
            retry = done.get(key, {}).get("retry") == stamp
            pending.append((retry, -stamp[3], key, host, path, stamp))
    ordered = sorted(pending)
    fresh = sum(not row[0] for row in ordered[batch:])
    for retry, _, _, host, _, _ in ordered[batch:]:
        if retry:
            gaps[host]["unavailable"] = gaps[host].get("unavailable", 0) + 1
    for _, _, key, host, file, stamp in ordered[:batch]:
        scanned += 1
        problems = {}
        try:
            profile = profiles[host]
            turns = importer._parse_jsonl_turns(file, host, diagnostics=problems)
            if not turns:
                problems["no_messages"] = 1
            # 如果读期间宿主继续写，下一批重新核对，绝不把未读部分标为完成。
            if (file, stamp) not in importer.session_files(host, str(file), {}):
                raise ValueError("source moved")
            rows = importer.messages(turns, source=file.name)
            added += lib.ingest(host, rows, profile=profile)["added"]
            done[key] = dict(stamp=stamp, gaps=problems)
        except memory.FAILURES:
            done[key] = dict(retry=stamp)
            problems["unavailable"] = 1
        for reason, n in problems.items():
            gaps[host][reason] = gaps[host].get(reason, 0) + n
    gaps = {h: v for h, v in gaps.items() if v}
    report = dict(ok=not gaps and not intake["pending"] and not intake["conflicts"],
                  conflicts=intake["conflicts"], scanned=scanned, added=added,
                  remaining=fresh + sum(g.get("unavailable", 0) for g in gaps.values()),
                  untried=fresh, gaps=gaps, inbox_pending=intake["pending"])
    waiting = {row[3] for row in ordered[batch:]}
    report["history"] = {h: "awaiting_source" if gaps.get(h, {}).get("missing_source")
                         else "gaps" if h in gaps else "queued" if h in waiting else "ready"
                         for h, p in profiles.items() if p.get("history")}
    progress = dict(files=done, last=report)
    if progress != _load(checkpoint, {}):
        memory.atomic(checkpoint, shadow._json(progress))
    return report


def sync(lib, *, batch=16):
    """每个批次独立落盘。断电只会重看末批，原始消息的身份维持幂等。"""
    readgate._identity(lib.gate)
    with file_lock(lib.gate / "maintenance.lock"):
        report = _increment(lib, batch)
        report["night"] = _night(lib, briefing._now_dt())
        return report


def start(lib):
    """常驻调度器未在线时也能完成首次补录。父进程不等待全量历史。"""
    try:
        subprocess.Popen([sys.executable, "-I", "-B", str(Path(__file__).resolve()), str(lib.home)],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         cwd=lib.home, start_new_session=True)
    except OSError:
        return "retry_on_next_sync"
    return "started"


def background(lib):
    try:
        readgate._identity(lib.gate)
        with file_lock(lib.gate / "worker.lock", timeout=0):
            while True:
                report = sync(lib)
                if not report["untried"]:
                    return
    except memory.FAILURES:
        return


def listen(lib):
    """只在已绑定的宿主进程存活期间运行。多实例轮选同一个维护者。"""
    stop = threading.Event()

    def run():
        while not stop.is_set():
            try:
                with file_lock(lib.gate / "worker.lock", timeout=0):
                    while not stop.is_set():
                        report = sync(lib)
                        stop.wait(1 if report.get("untried") else 60)
            except memory.FAILURES:
                stop.wait(60)
    with lib.lock():
        state = lib._head()
    if briefing.plan(lib)["dream"] or any(p["history"] for p in state.get("profiles", {}).values()):
        worker = threading.Thread(target=run, name="dreamory-maintenance")
        worker.start()

        def close():
            stop.set()
            worker.join()
        return close
    return None


if __name__ == "__main__":
    background(Library(sys.argv[1]))
