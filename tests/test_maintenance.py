"""固定本地时钟，不注册系统任务。"""
import datetime as dt
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from adapters import schedule
from adapters.cli import main
from adapters.index import Library
from core import briefing, evolution, inbox, memory


def clock(day, time="08:15"):
    return dt.datetime.fromisoformat(f"2026-04-{day:02d}T{time}:00+08:00")


def row(n, day, text, kind="daily", **kw):
    return dict(kind=kind, text=text, ts=clock(day, "11:00").isoformat(), locator=str(n),
                session="page", **kw)


def book(tmp_path):
    lib = Library.create(tmp_path / "notes", ["codex", "claude"])
    schedule.configure(lib, dream="03:25", brief="08:00", receiver="codex")
    return lib


def test_choose_times_only_for_selected_receiver(tmp_path):
    lib = book(tmp_path)
    for kwargs in [dict(dream="24:00"), dict(brief="00:60"), dict(receiver="unselected"),
                   dict(dream="8:15"),dict(dream=True)]:
        with pytest.raises(ValueError):
            schedule.configure(lib, **kwargs)
    assert schedule.status(lib)["plan"]["dream"] == "03:25"
    assert schedule.status(lib)["plan"]["brief"] == "08:00"
    schedule.configure(lib, dream="off")
    assert not schedule.status(lib)["plan"]["dream"]
    assert schedule.status(lib)["plan"]["brief"] == "08:00"
    lib.bind(["claude"])
    assert not schedule.status(lib)["plan"]["brief"]


def test_idle_sleep_late_increment_and_changed_preference(tmp_path):
    lib = book(tmp_path)
    lib.ingest("codex", [row(1, 2, "我喜欢条纹布", "raw", speaker="user"),
                         row(2, 5, "下周要交印刷样稿"), row(3, 7, "打样完成")])
    assert not lib.reader("codex").read("条纹布", source="longterm")
    assert schedule.tick(lib, now=clock(3, "02:00"))["processed"] == 0
    first = schedule.tick(lib, now=clock(3))
    assert first["processed"] == 1 and first["days"] == ["2026-04-02"]
    assert lib.reader("codex").read("条纹布", source="longterm")
    assert "条纹布" in (lib.root/"LongTerm.md").read_text()
    assert not schedule.tick(lib, now=clock(3))["processed"]
    later = schedule.tick(lib, now=clock(8))
    assert later["processed"] == 2 and later["days"] == ["2026-04-05", "2026-04-07"]
    lib.ingest("codex", [row(4, 4, "迟来的蓝印花布"), row(5, 7, "我不再喜欢条纹布", "raw", speaker="user")])
    late = schedule.tick(lib, now=clock(8))
    assert late["processed"] == 2 and late["days"] == ["2026-04-04", "2026-04-07"]
    items = lib.reader("codex").read("条纹布", source="longterm")
    assert len(items) == 1 and "不再" in items[0]["text"]
    assert len(lib.reader("codex").read("条纹布", source="raw", history=True)) == 2
    lib.rebuild()
    assert "我喜欢条纹布" not in (lib.root/"LongTerm.md").read_text()
    assert not schedule.tick(lib, now=clock(9))["processed"]


def test_repeated_practices_stay_trials_no_historical_skill_and_recall_is_revocable(tmp_path):
    lib = book(tmp_path)
    uid, second, third = lib.ingest("codex", [
        row(1, 3, "回放中断先检查磁盘空间。验证：补录通过", "fix"),
        row(2, 4, "回放中断先检查磁盘空间。验证：小批通过", "fix"),
        row(3, 4, "缺少字形先检查字体安装。", "fix", historical=True)])["ids"]
    assert lib.reader("codex").read("磁盘空间", source="practices")
    report = schedule.tick(lib, now=clock(5))
    assert report["methods"] == 1 and report["skills_created"] == 0
    card, = evolution.list_methods(lib.home)
    assert card["status"] == evolution.STATUS_TRIAL
    assert not evolution.evaluate_promotion(lib.home, card["id"])["eligible"]
    assert not lib.reader("claude").read("磁盘空间", source="practices")
    assert len(lib.reader("codex").read("磁盘空间", source="practices")) == 1
    assert not list(lib.home.rglob("SKILL.md"))
    lib.change(second,"withdraw")
    assert "补录通过" in lib.reader("codex").read("磁盘空间", source="practices")[0]["text"]
    lib.change(uid, "withdraw")
    assert not lib.reader("codex").read("磁盘空间", source="practices")
    assert "磁盘空间" not in (lib.root / "Practices.md").read_text()
    assert "磁盘空间" not in json.dumps(evolution.list_methods(lib.home),ensure_ascii=False)


def test_crash_after_curating_retries_without_duplicate_methods(tmp_path,monkeypatch):
    lib = book(tmp_path)
    lib.ingest("codex",[row(1, 1, "表格错列先核对首行标题", "fix")])
    original = memory.atomic
    def fail(path, data):
        if path.name == "night.json":
            raise OSError("power cut")
        original(path, data)
    with monkeypatch.context() as patch:
        patch.setattr(memory, "atomic", fail)
        with pytest.raises(OSError):
            schedule.tick(lib, now=clock(2))
    with ThreadPoolExecutor(3) as pool:
        reports = list(pool.map(lambda _: schedule.tick(lib, now=clock(3)), range(3)))
    assert sum(r["processed"] for r in reports) == 1
    assert len(evolution.list_methods(lib.home)) == 1
    assert schedule.status(lib)["night"]["pending"] == 0


def test_brief_only_after_time_for_selected_host_and_delivery_ack(tmp_path,monkeypatch):
    lib = book(tmp_path)
    lib.ingest("codex",[row(1, 4, "碧潭项目验收通过", "decision"), row(2, 4,"明天记得交付图纸"),
                        row(3, 3,"待办：加盖公章"), row(4, 4,"已完成：加盖公章"),
                        row(5, 4,"仅自己可见，茉莉花"), row(6, 2,"待办：采购砂石"),
                        row(7, 4,"已取消：采购砂石"), row(8, 2,"待办：清点木料")])
    now = clock(5, "07:59")
    monkeypatch.setattr(briefing, "_now_dt", lambda *a: now)
    assert "昨日" not in lib.reader("codex").deliver("s")
    now = clock(5)
    assert not lib.reader("claude").deliver("other")
    a, b = lib.reader("codex"), lib.reader("codex")
    packet = a.deliver("one", defer=True)
    assert "昨日" in packet and "碧潭" in packet and "交付图纸" in packet and "清点木料" in packet
    assert not any(t in packet for t in ("加盖","茉莉花","采购砂石"))
    def offline():
        raise OSError("disconnected")
    assert not a.emit(offline)
    packets = [r.deliver(s, defer=True) for r,s in ((a,"retry"), (b,"other"))]
    out = []
    for reader, p in zip((a,b), packets):
        reader.emit(lambda: out.append(p))
    assert out == [packet]
    assert "昨日" not in lib.reader("codex").deliver("again")


def test_brief_rechecks_revocation_between_selection_and_send(tmp_path,monkeypatch):
    lib = book(tmp_path)
    uid, = lib.ingest("claude",[row(1, 4, "青丘项目进展顺利", "decision")])["ids"]
    lib.change(uid, "share", hosts=["codex"])
    monkeypatch.setattr(briefing, "_now_dt", lambda *a:clock(5))
    r = lib.reader("codex")
    assert "青丘" in r.deliver("first", defer=True)
    lib.change(uid, "revoke")
    assert not r.emit(lambda: pytest.fail("stale brief"))
    assert not lib.reader("codex").deliver("next")
    assert not schedule.status(lib).get("last_brief")


def test_schedule_cli_and_no_empty_brief(tmp_path,capfd):
    home = tmp_path/"data"
    assert not main(["setup","tiny","--home",str(home),"--dream-at","02:45",
                     "--brief-at","08:00","--receive","tiny"])
    assert json.loads(capfd.readouterr().out)["schedule"]["receiver"] == "tiny"
    lib=Library(home)
    assert not lib.reader("tiny").deliver("no-brief")
    assert not main(["sync","--home",str(home)])
    assert not json.loads(capfd.readouterr().out)["night"]["processed"]


def test_small_caller_budget_never_marks_a_partial_brief_delivered(tmp_path, monkeypatch):
    lib = book(tmp_path)
    lib.ingest("codex", [row(1, 4, "项目验收通过"), row(2, 4, "记得装订样稿"),
                         row(3, 2, "待办：整理底图")])
    monkeypatch.setattr(briefing, "_now_dt", lambda *a: clock(5))
    reader = lib.reader("codex")
    assert not reader.deliver("limited", limit=200)
    assert not briefing.last_brief(lib)
    packet = reader.deliver("retry")
    assert all(section in packet for section in ("昨日进展", "今天接续", "未结"))
    assert not reader.deliver("retry")
    assert "昨日进展" not in reader.deliver("again")


def test_long_brief_is_shortened_only_in_delivery(tmp_path, monkeypatch):
    lib = book(tmp_path)
    text = "北苑项目验收通过" + "测试范围覆盖主流程和导入。" * 8
    lib.ingest("codex", [row(1, 4, text), row(2, 4, "记得签收资料"), row(3, 2, "待办：归还样件")])
    monkeypatch.setattr(briefing, "_now_dt", lambda *a: clock(5))
    reader = lib.reader("codex")
    packet = reader.deliver("short")
    assert text[:48] + "…" in packet and "未结" in packet
    assert reader.read("北苑", source="daily")[0]["text"] == text
