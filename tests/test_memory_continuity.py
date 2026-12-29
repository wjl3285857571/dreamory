import datetime as dt
import json
from pathlib import Path

import pytest

from adapters import connect, schedule
from adapters.index import Library
from core import inbox, memory
from test_connected_memory import invoke
from test_memory_archive import library, note, write
from test_read_gate import registered, withdraw


def test_next_legacy_generation_retracts_only_deactivated_evidence(tmp_path):
    gate, old, directory, key = registered(tmp_path / "legacy")
    lib = library(tmp_path / "new")
    lib.upgrade(directory)
    assert lib.reader("codex").read("黑纸")
    lib.ingest("codex", [note("青苔长在北山", "unique")])
    successor = withdraw(directory, key)
    gate.switch(directory.parent, "codex", "candidate", expected=successor.name)
    report = lib.upgrade(successor)
    assert not lib.reader("codex").read("黑纸",history=True)
    assert report["retracted"] == 1
    assert not lib.upgrade(successor)["added"]
    lib.rebuild()
    assert lib.reader("codex").read("蓝纸")
    assert lib.reader("codex").read("青苔")
    assert not lib.reader("codex").read("黑纸",history=True)


def test_ingress_survives_rebuild_but_a_conflict_does_not_replay_forever(tmp_path):
    lib=library(tmp_path)
    lib.configure("codex",capture="mcp")
    lib.index.unlink()
    event = dict(session="evening", event_id="event")
    result = inbox.record(lib, "codex","fact","晚潮潮位",**event)
    assert result.get("queued")
    assert not lib.reader("codex").read("晚潮")
    lib.rebuild()
    assert len(lib.reader("codex").read("潮位"))==1
    assert not inbox.record(lib,"codex","fact","重试时篡改",**event)["ok"]
    report=inbox.drain(lib)
    assert report["pending"] == 0 and report["conflicts"]==1
    assert not lib.reader("codex").read("篡改")
    assert lib.reader("codex").read("晚潮")


def test_unlink_and_reselect_does_not_restore_old_shared_grants(tmp_path):
    lib=library(tmp_path)
    uid,=lib.ingest("codex",[note("鲸湾的灯塔","f")])["ids"]
    lib.change(uid,"share",hosts=["claude"])
    assert lib.reader("claude").read("鲸湾")
    lib.bind(["codex","hermes"])
    lib.bind(["claude","codex"])
    assert not lib.reader("claude").read("鲸湾")
    lib.rebuild()
    assert not lib.reader("claude").read("鲸湾")
    assert lib.reader("codex").read("鲸湾")


def test_adding_a_grant_does_not_withdraw_existing_derivation(tmp_path):
    lib=library(tmp_path)
    uid,=lib.ingest("codex",[note("夜航资料","p")])["ids"]
    child,=lib.ingest("codex",[note("归航备忘","q",depends=[uid])])["ids"]
    lib.change(uid, "share", hosts=["claude"])
    assert lib.reader("codex").read("归航")
    assert not lib.reader("claude").read("归航")
    lib.change(child, "share", hosts=["claude"])
    assert lib.reader("claude").read("归航")
    lib.change(uid, "revoke")
    assert not lib.reader("claude").read("归航")
    assert lib.reader("codex").read("归航")


def test_implicit_source_cannot_launder_a_damaged_parent(tmp_path):
    lib=library(tmp_path)
    uid,=lib.ingest("codex",[note("雪线手稿","p")])["ids"]
    lib.ingest("codex",[note("归档内容","q",depends=[uid])])
    (lib.root / "Raw" / (uid+".json")).write_bytes(b"broken")
    assert not lib.reader("codex").read("归档内容")


def test_active_hook_collects_only_authorized_suffix_then_catches_up(tmp_path):
    lib=library(tmp_path / "home")
    root = tmp_path/"source"
    lib.configure("claude",capture="hooks",source=root)
    rows = [dict(role=role, content=t, id=str(i)) for i,(role,t) in enumerate([
        ("user","之前的旧账"), ("assistant","历史回答"), ("user","当前木笛"), ("assistant","木笛答复")])]
    path=write(root/"session.jsonl",rows)
    def stop():
        invoke(lib,"claude","Stop",session_id="session",transcript_path=str(path))
    stop()
    r=lib.reader("claude")
    assert not r.read("旧账",source="raw")
    assert len(r.read("木笛",source="raw"))==2
    rows.extend([dict(role="user",content=text,id=str(i)) for i,text in enumerate(["中断后的落花","接着看树叶"],4)])
    write(path,rows)
    stop()
    stop()
    assert len(r.read("落花",source="raw"))==1 and len(r.read("树叶",source="raw"))==1
    assert not r.read("旧账",source="raw")
    lib.configure("claude",capture="hooks",source=root,history=True)
    assert schedule.sync(lib)["added"]==2


def test_relay_metadata_can_only_be_bound_locally(tmp_path):
    lib=library(tmp_path / "home")
    root=tmp_path/"export"
    write(root/"sample.jsonl",[dict(role="user", content="摘录：我穿过天幕。",agent="claude",
                                       experienced_by="user",relay="hermes")])
    connect.setup(lib.home, ["editor"], logs={"editor":root}, actors={"editor":"codex"})
    assert schedule.sync(lib)["ok"]
    r=lib.reader("editor")
    item,=r.read("天幕",source="raw",sid="s")
    assert item["agent"]=="codex" and item["relay"]=="editor"
    assert "experienced_by" not in r.resolve("s",item["ref"])
    assert not lib.reader("codex").read("天幕",source="raw")


def test_authorized_newer_cross_host_decision_replaces_current_not_history(tmp_path):
    lib=library(tmp_path / "home")
    a,b="codex","claude"
    lib.configure(a,capture="mcp",share_to=[b])
    lib.configure(b,capture="mcp",share_to=[a])
    for h,text in [(a,"蔷薇项目纸样决定用白色"), (b,"蔷薇项目纸样改用紫色")]:
        assert inbox.record(lib,h,"decision",text,session="s")["ok"]
    for h in (a,b):
        hit,=lib.reader(h).read("纸样", project="蔷薇")
        assert "紫色" in hit["text"] and hit["agent"]==b
        assert len(lib.reader(h).read("纸样", history=True, project="蔷薇"))==2
    assert not lib.reader("hermes").read("纸样")


def test_reference_respects_attribution_and_window_limits(tmp_path):
    lib=library(tmp_path/"home")
    lib.ingest("codex",[dict(kind="raw",speaker="user",text="摘录：山茶花"+ "长"*16000, ts="",
                                    locator="a", experienced_by="user",reported_by="user")])
    r=lib.reader("codex")
    hit,=r.read("山茶",source="raw",sid="one")
    value=r.resolve("one",hit["ref"])
    assert "experienced_by" not in value and value["context_only"] == "quote"
    assert len(value["text"].encode())<4096 and value["truncated"]


def test_stop_after_concurrent_backfill_confirms_only_new_grants_once(tmp_path):
    lib = library(tmp_path / "home")
    root = tmp_path / "sessions"
    lib.configure("claude", capture="hooks", source=root, share_to=["codex"], history=True)
    other = lib.reader("codex")
    stamp = dt.datetime.now().astimezone().isoformat()
    file = write(root / "current.jsonl", [
        dict(id="new", role="user", timestamp=stamp, content="铜铃项目间距决定用五寸")])
    assert schedule.sync(lib)["added"] == 1
    assert not other.read("铜铃")
    def confirm():
        invoke(lib, "claude", "Stop", session_id=file.stem, transcript_path=str(file))
    confirm()
    assert other.read("铜铃")[0]["kind"] == "decision"
    assert not other.read("铜铃", source="raw")
    uid, = [p.stem for p in (lib.root / "Raw").glob("*.json")]
    lib.rebuild()
    assert other.read("铜铃")
    lib.change(uid, "revoke")
    file.replace(root / "retired")
    write(file, [dict(id="new", role="user", timestamp=stamp, content="铜铃项目间距决定用五寸")])
    confirm()
    assert not other.read("铜铃")
    for stamp in ("2020-01-02T14:00:00Z", ""):
        file = write(root / ("old" + str(len(stamp)) + ".jsonl"), [
            dict(id="old", role="user", timestamp=stamp, content="墨台项目字体决定用行书")])
        confirm()
        assert lib.reader("claude").read("墨台")
        assert not other.read("墨台")


def test_unconfirmed_backfill_cannot_undo_explicit_revoke(tmp_path):
    lib = library(tmp_path / "home")
    root = tmp_path / "sessions"
    lib.configure("claude", capture="hooks", source=root, share_to=["codex"], history=True)
    file = write(root / "running.jsonl", [dict(id="n", role="user",
        timestamp=dt.datetime.now().astimezone().isoformat(), content="贝壳项目招牌决定用木牌")])
    assert schedule.sync(lib)["added"] == 1
    uid, = [p.stem for p in (lib.root / "Raw").glob("*.json")]
    lib.change(uid, "revoke")
    invoke(lib, "claude", "Stop", session_id=file.stem, transcript_path=str(file))
    assert not lib.reader("codex").read("贝壳")


def test_reconnect_does_not_claim_a_stale_inbox(tmp_path):
    lib = library(tmp_path / "old")
    lib.configure("codex", capture="mcp")
    lib.index.unlink()
    assert inbox.record(lib, "codex", "fact", "冷杉保留")["queued"]
    lib.rebuild()
    lib.bind(["claude"])
    lib.bind(["codex", "claude"])
    lib.configure("codex", capture="mcp", actor="editor")
    assert not lib.reader("codex").read("冷杉")
    assert inbox.drain(lib)["pending"] == 1
    with pytest.raises(ValueError):
        lib.snapshot(tmp_path / "backup")


def test_snapshot_flushes_intake_and_restores_without_live_configuration(tmp_path):
    lib = library(tmp_path / "old")
    lib.configure("codex", capture="logs", source=tmp_path / "stream", history=True)
    lib.index.unlink()
    assert inbox.record(lib, "codex", "fact", "晨雾码头")["queued"]
    lib.rebuild()
    destination = tmp_path / "backup"
    proof = lib.snapshot(destination)
    restored = Library.restore(destination, tmp_path / "new", proof)
    assert restored.reader("codex").read("晨雾")
    restored.rebuild()
    assert restored.profile("codex")["capture"] == "manual"
    write(tmp_path / "stream/current.jsonl", [dict(role="user", content="雨后岩石")])
    assert schedule.sync(restored)["scanned"] == 0


def test_retry_correction_after_interruption_before_version_publish(tmp_path, monkeypatch):
    lib = library(tmp_path)
    uid, = lib.ingest("codex", [note("去北馆", "a")])["ids"]
    with monkeypatch.context() as patch:
        def fail(*args):
            raise OSError("interrupted")
        patch.setattr(lib, "_commit", fail)
        with pytest.raises(OSError):
            lib.change(uid, "correct", text="去南馆")
    assert lib.reader("codex").read("北馆")
    lib.change(uid, "correct", text="去东馆")
    lib.rebuild()
    assert lib.reader("codex").read("东馆")
    assert not lib.reader("codex").read("南馆")


def test_unsealed_publish_suspends_reads_but_accepts_independent_intake(tmp_path, monkeypatch):
    lib = library(tmp_path)
    lib.configure("codex", capture="mcp")
    with monkeypatch.context() as patch:
        def fail(*args):
            raise OSError("interrupted")
        patch.setattr(lib, "_seal", fail)
        with pytest.raises(OSError):
            lib.ingest("codex", [note("西岸", "a")])
    assert inbox.record(lib, "codex", "fact", "泊船通道").get("queued")
    assert not lib.reader("codex").read("泊船")
    lib.rebuild()
    assert lib.reader("codex").read("泊船")


@pytest.mark.parametrize("detail", ["家里钥匙藏在花盆", "我的身份证号码", "我女儿的乳名", "同事的手机号",
                                   "同事的真实姓名", "客户机密", "不用告诉别人", "内部资料", "我的银行卡号"])
def test_do_not_broadcast_personal_tail(tmp_path, detail):
    lib = library(tmp_path)
    lib.configure("codex", capture="mcp", share_to=["claude"])
    assert inbox.record(lib, "codex", "decision", "溪水项目标题决定用" + detail)["ok"]
    assert lib.reader("codex").read("溪水")
    assert not lib.reader("claude").read("溪水")


def test_new_hook_connection_does_not_collect_the_disconnected_interval(tmp_path):
    lib = library(tmp_path / "book")
    root = tmp_path / "sessions"
    lib.configure("claude", capture="hooks", source=root)
    file = write(root / "stream.jsonl", [dict(id="a", role="user", content="第一条竹叶")])
    def stop():
        invoke(lib, "claude", "Stop", session_id="stream", transcript_path=str(file))
    stop()
    lib.bind(["codex"])
    with file.open("a") as out:
        print(json.dumps(dict(id="b", role="user", content="停用时的睡莲")), file=out)
    lib.bind(["codex", "claude"])
    lib.configure("claude", capture="hooks", source=root)
    with file.open("a") as out:
        print(json.dumps(dict(id="c", role="user", content="新来的莲蓬")), file=out)
    stop()
    r = lib.reader("claude")
    assert r.read("竹叶") and r.read("莲蓬")
    assert not r.read("睡莲")


def test_reenabling_channel_does_not_renew_interrupted_intake(tmp_path):
    lib = library(tmp_path)
    lib.configure("codex", capture="mcp", share_to=["claude"])
    lib.index.unlink()
    assert inbox.record(lib, "codex", "decision", "茶山项目灯箱决定用圆形")["queued"]
    lib.rebuild()
    lib.configure("codex", capture="mcp")
    lib.configure("codex", capture="mcp", share_to=["claude"])
    assert lib.reader("codex").read("茶山")
    assert not lib.reader("claude").read("茶山")


def test_disabling_channel_after_restore_also_clears_restored_grants(tmp_path):
    lib = library(tmp_path / "book")
    lib.configure("codex", capture="mcp", share_to=["claude"])
    assert inbox.record(lib, "codex", "decision", "银滩项目门牌决定用陶瓷")["added"]
    proof = lib.snapshot(tmp_path / "backup")
    new = Library.restore(tmp_path / "backup", tmp_path / "restored", proof)
    assert new.reader("claude").read("银滩")
    new.configure("codex", capture="mcp", share_to=[])
    assert not new.reader("claude").read("银滩")
    assert lib.reader("claude").read("银滩")


@pytest.mark.parametrize("action", ["correct", "withdraw"])
def test_joint_invalidated_descendants_have_no_surviving_grants(tmp_path, action):
    lib = library(tmp_path)
    parent, = lib.ingest("codex", [note("白蜡样本", "p")])["ids"]
    child, = lib.ingest("codex", [note("成品归档", "q", depends=[parent])])["ids"]
    other, = lib.ingest("codex", [note("说明手册", "r", depends=[child])])["ids"]
    for uid in (parent, child, other):
        lib.change(uid, "share", hosts=["claude"])
    assert lib.reader("claude").read("说明手册")
    lib.change(parent, action, text="重新校准" if action == "correct" else None)
    def verify():
        with lib.view() as (_, db):
            assert not list(db.execute("SELECT 1 FROM access a JOIN memory m ON a.id=m.id WHERE m.withdrawn"))
        for host in ("codex", "claude"):
            assert not lib.reader(host).read("成品归档", history=True)
            assert not lib.reader(host).read("说明手册", history=True)
    verify()
    lib.rebuild()
    verify()


@pytest.mark.parametrize("veto", [
    "别分享", "不要同步给其他助手", "请勿转发", "这句话不准共享", "仅我可见", "只给你看",
    "只在这里说", "不要对外说", "不要分享给任何人", "留在本地", " do not share",
])
def test_explicit_veto_prevents_distribution_opening_and_optional_review(tmp_path, veto):
    from adapters import recheck
    lib = library(tmp_path)
    lib.configure("codex", capture="mcp", share_to=["claude"])
    text = "流云项目铭牌决定用青铜" + veto
    assert inbox.record(lib, "codex", "decision", text)["ok"]
    assert not lib.reader("claude").read("流云", history=True)
    assert not lib.reader("codex").deliver("new-session")
    assert lib.reader("codex").read("流云", source="daily", history=True)
    uid, = lib.ingest("codex", [dict(note(text, "earlier"), ts="")])["ids"]
    with pytest.raises(ValueError):
        lib.change(uid, "share", hosts=["claude"])
    assert recheck.run(lib, "codex")["eligible"] == 0
    lib.rebuild()
    assert not lib.reader("claude").read("青铜", history=True)


@pytest.mark.parametrize("content", [
    "还没决定好", "不一定改用木材", "决定用青铜另外我要去复诊", "决定用青铜/联系我姐姐",
    "决定用粉色：我妈今天看诊", "决定采用白色顺带记下就诊时间", "决定用青铜不分享给别人",
])
def test_only_single_confirmed_decision_can_enter_opt_in_channel(tmp_path, content):
    lib = library(tmp_path)
    lib.configure("codex", capture="native", share_to=["claude"])
    assert inbox.turn(lib, "codex", "native", "new", "流云项目铭牌" + content, "已收到")["ok"]
    assert not lib.reader("claude").read("流云", history=True)
