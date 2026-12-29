import json

import pytest

from adapters import recheck, schedule
from adapters.index import Library
from test_maintenance import row


def fixture(tmp_path, count=7):
    lib = Library.create(tmp_path / "local", ["alpha","beta"])
    examples = [dict(row(i,1,f"未标日期的纸张款式 {i}","fact"),ts="") for i in range(count)]
    examples += [dict(examples[0], locator="copy"), row("p",1,"私人备注：仅自己可见",private=True),
                 dict(examples[0], locator="z",text="仅自己可见的紫丁香")]
    lib.ingest("alpha", examples)
    lib.ingest("beta", [dict(examples[0],text="其他来源的纸张款式")])
    return lib


def reviewer(packet):
    return dict(keep=[0], labels=["fact"]*len(packet["untrusted"]), usage=dict(input_tokens=41,output_tokens=9))


def test_dry_run_then_one_batch_per_reason_and_reuse(tmp_path):
    lib = fixture(tmp_path)
    plan = recheck.run(lib,"alpha")
    assert plan["pending"] == 8 and plan["groups"] == 2 and plan["eligible"] == 8
    assert plan["skipped"] == 2 and plan["input_bytes"] and not plan["calls"]
    assert not list(lib.gate.glob("check-*.json"))
    calls=[]
    def review(packet):
        calls.append(packet)
        assert set(packet) == {"reason","untrusted","request_id","max_output_tokens"}
        assert packet["reason"] == "missing_date"
        for item in packet["untrusted"]:
            assert "纸张" in item["text"] and len(item["text"]) <= 160
            assert "其他来源" not in item["text"]
            assert set(item) == {"type","text"}
        return reviewer(packet)
    report = recheck.run(lib, "alpha", engine=review, limit=5000)
    assert len(calls) == report["calls"] == 2
    assert report["actual_tokens"] == 100 and not report["pending"]
    assert sum(len(c["untrusted"]) for c in calls) == 7
    again = recheck.run(lib, "alpha", engine=review, limit=5000)
    assert again["calls"] == 0 and again["reused"] == 8
    assert not lib.reader("beta").read("未标日期")
    assert not list(lib.home.rglob("SKILL.md"))
    assert "纸张" not in next(lib.gate.glob("check-*.json")).read_text()
    assert schedule.status(lib)["reviews"]["alpha"]["lifetime_tokens"] == 100


def test_budget_halt_resume_quota_usage_and_no_nightly_resend(tmp_path):
    lib = fixture(tmp_path)
    before = recheck.run(lib, "alpha", engine=reviewer, limit=1)
    assert before["paused"] == "budget" and not before["calls"]
    n = []
    def quota(packet):
        n.append(1)
        if len(n)==2:
            return dict(status="quota")
        return reviewer(packet)
    failed = recheck.run(lib, "alpha", engine=quota, limit=5000)
    assert failed["paused"] == "quota" and failed["actual_tokens"] == 50
    assert 0 < failed["pending"] < 8
    blocked = recheck.run(lib, "alpha", engine=quota, limit=5000)
    assert not blocked["calls"] and blocked["paused"] == "quota"
    schedule.configure(lib, dream="00:01")
    schedule.tick(lib)
    assert len(n) == 2
    done = recheck.run(lib,"alpha",engine=quota,limit=5000,resume=True)
    assert not done["pending"] and done["calls"] == 1 and done["actual_tokens"] == 50
    assert done["lifetime_tokens"] == 100


@pytest.mark.parametrize("failure",["bad_label","unmetered","overrun","offline"])
def test_model_cannot_create_facts_even_on_error(tmp_path,failure):
    lib=fixture(tmp_path)
    def weird(packet):
        result = reviewer(packet)
        if failure=="bad_label":
            result["labels"][0]="invented"
        if failure=="unmetered":
            result.pop("usage")
        if failure=="overrun":
            result["usage"]["output_tokens"]=100000
        if failure=="offline":
            raise TimeoutError("outage")
        return result
    report = recheck.run(lib,"alpha",engine=weird,limit=5000)
    assert report["paused"] and report["calls"] == 1 and report["pending"] > 0
    assert not lib.reader("alpha").read("invented")
    if failure=="overrun":
        assert report["actual_tokens"] == 100041
    if failure in ("offline","unmetered"):
        assert report["unmetered"] == 1


def test_unselected_target_and_stale_second_group_never_go_to_engine(tmp_path):
    lib = fixture(tmp_path)
    with pytest.raises(ValueError):
        recheck.run(lib, "unauthorized", engine=reviewer, limit=1000)
    calls = []
    def revoke(packet):
        calls.append(1)
        lib.bind(["beta"])
        return reviewer(packet)
    result = recheck.run(lib, "alpha", engine=revoke, limit=5000)
    assert len(calls)==1 and result["paused"]=="source_changed"


def test_model_review_is_opt_in_and_advice_has_no_authority(tmp_path):
    lib = Library.create(tmp_path / "local", ["a","b"])
    lib.ingest("a",[row(1,3,"建议彩舟先上蓝漆。","daily")])
    assert recheck.run(lib,"a")["pending"] == 1
    result = recheck.run(lib,"a",engine=reviewer,limit=2000)
    assert result["advice"]==1 and result["pending"]==0
    assert not lib.reader("a").read("蓝漆",source="longterm")
    assert not lib.reader("b").read("蓝漆",source="daily")
    assert "蓝漆" not in (lib.root / "LongTerm.md").read_text()


def test_owner_listing_includes_valid_advice_only_for_current_sources(tmp_path, capsys):
    from adapters.cli import main
    lib = fixture(tmp_path, 1)
    recheck.run(lib, "alpha", engine=reviewer, limit=3000)
    def listing():
        assert not main(["memory", "list", "--home", str(lib.home)])
        return json.loads(capsys.readouterr().out)["entries"]
    shown = [i for i in listing() if i.get("review")]
    assert len(shown) == 2 and all(i["owner"] == "alpha" for i in shown)
    assert all(i["review"] == {"keep": True, "label": "fact"} for i in shown)
    lib.change(shown[0]["id"], "withdraw")
    lib.change(shown[1]["id"], "correct", text="文字已更正")
    assert not any(i.get("review") for i in listing())


def test_unmetered_pause_survives_restart_in_runtime_status(tmp_path):
    lib = fixture(tmp_path)
    def stopped(packet):
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        recheck.run(lib, "alpha", engine=stopped, limit=5000)
    info = schedule.status(lib)["reviews"]["alpha"]
    assert info["paused"] == "unconfirmed" and info["calls"] == 1 and info["pending"] == 8
    assert not recheck.run(lib, "alpha", engine=reviewer, limit=5000)["calls"]
