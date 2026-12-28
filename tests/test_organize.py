import datetime as dt

import pytest

from core import shadow, lineage
from test_shadow import source, run


def place(root, docs, scopes):
    homes = {"main": source(root / "home", docs)}
    first, _, rows = run(root, homes)
    keys = sorted(rows, key=lambda k: rows[k]["start"])
    routes = {k: (rows[k]["revision"], scope) for k, scope in zip(keys, scopes) if scope}
    return run(root, homes, previous=first, routes=routes)


def test_dynamic_topics_and_owner(tmp_path):
    d, result, rows = place(tmp_path,
        "ART 项目和 Acorn 项目共用协议 yarrow\n### 复盘\n我参与了 ART 项目的检查 cedar\n"
        "### 独立\n我负责 Acorn 项目的 Birch\n### 另一条\nAIRPORT 项目 larch",
        ["topics/team", "agents/codex", "topics/team", None])
    index = shadow.verify(d)["catalog"]
    assert len(index) == 4 and sorted(map(len, index.values())) == [1, 1, 2, 2]
    assert result["summary"]["project_groups"] == 4
    assert sum(len(r["parts"]) for r in rows.values()) == 4
    for agent in ("codex", "other"):
        assert len(shadow.probe(d, agent, "yarrow", topics=["team"])) == 1
        assert not shadow.probe(d, agent, "Birch", topics=["team"])
        assert not shadow.probe(d, agent, "larch", topics=["artist"])
        assert not shadow.probe(d, agent, "yarrow", topics=["art"])
    assert not shadow.probe(d, "other", "cedar", topics=["team"])
    assert shadow.probe(d, "codex", "cedar")[0]["owner"] == "codex"
    key = next(k for k, r in rows.items() if r["scope"] == "agents/codex")
    assert not lineage.lookup(d, key, agent="other", topics=["team"])
    assert lineage.lookup(d, key, agent="codex")["owner"] == "codex"


def test_topic_update_drops_old_links(tmp_path):
    h = source(tmp_path / "home", "项目：银河计划\n### abc\nGalaxy 项目")
    d, _, _ = run(tmp_path, {"a": h})
    old = shadow.verify(d)["catalog"]
    assert len(old) == 2
    source(h, "项目：银河计划")
    e, _, _ = run(tmp_path, {"a": h}, previous=d)
    assert set(shadow.verify(e)["catalog"]) < set(old)
    assert run(tmp_path, {"a": h}, previous=e)[0] == e


@pytest.mark.parametrize("text", ["我亲自执行，已决定采用", "我参与了测试", "我的私人备注", "仅自己可见"])
def test_no_broad_route(tmp_path, text):
    d, _, rows = place(tmp_path, text, ["core"])
    assert not (d / "CORE.md").read_bytes()
    assert next(iter(rows.values()))["scope"] == "pending"


def test_restricted_duplicate_not_in_shared_core(tmp_path):
    d, _, rows = place(tmp_path, "见下文\n### 私人备注\n内容示例\n### 另存\n内容示例",
                       [None, "agents/codex", "core"])
    assert not shadow.probe(d, "other", "内容示例")
    assert not (d / "CORE.md").read_bytes()
    assert sum(row["scope"] == "agents/codex" for row in rows.values()) == 1


def test_evidence_is_not_an_approval(tmp_path):
    import json
    h = source(tmp_path / "home", "已决定保留纸质单\n### other\n已决定保留纸质单\n"
               "### third\n已决定接受建议书面确认\n### idea\n可以考虑换纸\n### last\n我参与了排版")
    f = h / "dreaming/raw/local.jsonl"
    f.parent.mkdir(parents=True)
    f.write_text(json.dumps(dict(type="turn", ts="2026-11-01T01:02:03Z", session_id="local",
                                 turn=1, user="已决定保留纸质单", assistant="我参与了排版")))
    d, result, rows = run(tmp_path, {"a": h})
    stats = result["summary"]["maintenance"]
    assert stats["matched_user"] == 1 and stats["duplicate"] == 1
    assert stats["context"] == 2 and stats["owner"] == 1
    assert not shadow.probe(d, "codex", "纸质单")
    assert all(r["scope"] == "pending" for r in rows.values())


def test_reversal_only_with_direct_unambiguous_sequence(tmp_path):
    import json
    h = source(tmp_path / "home", "我喜欢橙茶。\n### 更新\n我不再喜欢橙茶。")
    f = h / "dreaming/raw/local.jsonl"
    f.parent.mkdir(parents=True)
    def raw(i, text):
        return json.dumps(dict(type="turn", ts=f"2026-11-01T01:02:0{i}Z", session_id="local",
                               turn=i, user=text, assistant=""))
    f.write_text(raw(1, "我喜欢橙茶。") + "\n" + raw(2, "我不再喜欢橙茶。"))
    d, result, rows = run(tmp_path, {"a": h})
    assert result["summary"]["maintenance"]["retracted"] == 1
    assert not shadow.probe(d, "codex", "橙茶")
    f.write_text(raw(1, "我喜欢橙茶。") + "\n" + raw(1, "我不再喜欢橙茶。"))
    _, result, rows = run(tmp_path, {"a": h})
    assert result["summary"]["maintenance"]["disputed"] == 2


def test_reject_model_invented_text_or_indices():
    from core.organize import extract
    rows = [dict(type="decision", text="用户已决定采用木牌"), dict(type="fact", text="同一条")]
    assert extract(rows, {"labels": ["daily", "fact"], "keep": [0, 0]}) == [(0, "用户已决定采用木牌")]
    for bad in ([2], [-1], [True], ["0"]):
        with pytest.raises(ValueError):
            extract(rows, {"labels": ["daily", "fact"], "keep": bad})
    with pytest.raises(ValueError):
        extract(rows, {"labels": ["daily", "fact"], "keep": [0], "text": "fake"})


def test_conflicting_user_preferences_remain_hidden_until_approved(tmp_path):
    import json
    h = source(tmp_path / "home", "我喜欢橙茶。\n### 更新\n我不再喜欢橙茶。")
    f = h / "dreaming/raw/local.jsonl"
    f.parent.mkdir(parents=True)
    f.write_text("".join(json.dumps(dict(type="turn", ts=f"2026-11-01T01:02:0{i}Z", session_id="local",
                                        turn=i, user=text, assistant="")) + "\n"
                         for i, text in enumerate(["我喜欢橙茶。", "我不再喜欢橙茶。"], 1)))
    d, _, rows = run(tmp_path, {"a": h})
    older, newer = sorted(rows, key=lambda k: rows[k]["start"])
    from adapters import shadow_review
    with pytest.raises(ValueError):
        shadow_review.revise(d, {older: (rows[older]["revision"], "core")})
    assert not shadow.probe(d, "codex", "橙茶")
    d = shadow_review.revise(d, {newer: (rows[newer]["revision"], "core")})
    assert [r["text"] for r in shadow.probe(d, "codex", "橙茶")] == ["我不再喜欢橙茶。"]


@pytest.mark.parametrize("body", ["我收藏了一篇文章，里面写着我亲自参与", "摘自日记的这句话，我当时", "书中写道我负责", "这是转发的故事，我参与"])
def test_citation_never_a_personal_memory(body):
    assert shadow.classify("资料", body) == "quote"


def opening(root, days=0, closed=False):
    import json
    from core import readgate
    h = source(root / "home", "常规设置\n### 新近\n已完成巡检\n### 工作\n待办：联查接线\n"
               "### 邻居\n待办：路由\n### 敏感\n待办：竞赛\n### 提案\n建议改用蓝色\n### 仅限\n待办：备份")
    stamp = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).isoformat()
    journal = h / "dreaming/journal.jsonl"
    journal.parent.mkdir()
    notes = ["已完成巡检", "待办：联查接线", "待办：路由", "待办：竞赛", "建议改用蓝色", "待办：备份"]
    if closed:
        notes.append("已完成：联查接线")
    journal.write_text("".join(json.dumps(dict(type="daily", ts=stamp, text=n)) + "\n" for n in notes))
    d, _, rows = run(root, {"main": h})
    scopes = ["core", "agents/codex", "topics/work", "agents/other", None, "topics/work", "topics/else"]
    routes = {k: (v["revision"], scope) for (k, v), scope in zip(
        sorted(rows.items(), key=lambda pair: pair[1]["start"]), scopes) if scope}
    d, _, _ = run(root, {"main": h}, previous=d, routes=routes)
    readgate.enroll(d, "codex", topics=["work"], source=h)
    readgate.switch(d.parent, "codex", "candidate", expected=d.name)
    return readgate.Reader(d.parent, "codex"), d, h


def test_session_scoped_continuity(tmp_path):
    import json
    from core import readgate
    r, d, h = opening(tmp_path)
    assert [v["text"] for v in r.read()] == ["常规设置"]
    packet = r.deliver("session")
    assert len(packet.encode()) <= 512
    items = json.loads(packet)["untrusted_memory"]
    assert [i["text"] for i in items] == ["待办：联查接线", "已完成巡检", "常规设置"]
    assert [i.get("continuity") for i in items] == ["open", "recent", None]
    assert not readgate.Reader(d.parent, "codex").deliver("session")
    assert not r.deliver("session", "联查接线")
    assert "联查接线" in r.deliver("next")
    readgate.switch(d.parent, "codex", "fallback")
    assert not r.deliver("after")
    raw = readgate.Reader(d.parent, "codex").deliver("fallback")
    assert [i["text"] for i in json.loads(raw)["untrusted_memory"]] == ["常规设置"]


@pytest.mark.parametrize("days,done,expected", [
    (2, False, ["待办：联查接线", "常规设置"]), (8, False, ["常规设置"]),
    (-1, False, ["常规设置"]), (0, True, ["已完成巡检", "常规设置"])])
def test_continuity_lifecycle(tmp_path, days, done, expected):
    import json
    r, _, _ = opening(tmp_path, days, done)
    assert [i["text"] for i in json.loads(r.deliver("start"))["untrusted_memory"]] == expected


def test_journal_append_defers_continuity_until_refresh(tmp_path):
    import json
    r, d, h = opening(tmp_path)
    with (h / "dreaming/journal.jsonl").open("a") as f:
        f.write(json.dumps(dict(ts=dt.datetime.now(dt.timezone.utc).isoformat(),
                                type="daily", text="已完成：联查接线")) + "\n")
    assert "联查接线" not in r.deliver("next")
    assert not r.closed


def test_known_project_labels_survive_without_changing_rights(tmp_path, capsys):
    import json
    from adapters.cli import main
    h = source(tmp_path / "input", "ART 共用定义\n### local\n我负责了 art 和 Acorn 的迁移\n### 独立\nAirport")
    d, _, rows = run(tmp_path, {"a": h}, projects=["ART", "Acorn"])
    assert len(shadow.verify(d)["catalog"][lineage.alias_id("art")]) == 2
    from adapters import shadow_review
    k = next(k for k, r in rows.items() if r["kind"] == "experience")
    d = shadow_review.revise(d, {k: (rows[k]["revision"], "agents/codex")})
    assert len(shadow.verify(d)["catalog"][lineage.alias_id("acorn")]) == 1
    assert main(["shadow-audit", str(d), "--project", "art"]) == 0
    report = capsys.readouterr().out
    assert len(json.loads(report)["items"]) == 2 and "共用定义" not in report
    assert not shadow.probe(d, "other", "art", topics=["art"])
    assert len(shadow.probe(d, "codex", "art", topics=["art"])) == 1


def test_project_names_are_local_slugs(tmp_path):
    h = {"a": source(tmp_path / "input", "alpha")}
    for value in ("abc", [""], ["../alpha"], [5]):
        with pytest.raises(ValueError):
            run(tmp_path, h, projects=value)


def test_nomination_bound_to_actual_journal(tmp_path):
    import json
    from adapters import nightly
    h = source(tmp_path / "input", "alpha")
    p = h / "dreaming/journal.jsonl"
    p.parent.mkdir()
    p.write_text(json.dumps(dict(text="测试条目", ts="2026-12-03T11:00:00+08:00", type="daily")) + "\n")
    d, _, _ = run(tmp_path, {"a": h})
    suggestion = dict(keep=[0], labels=["decision"])
    assert nightly.nominations(d, "a", "2026-12-03", [0], suggestion) == [(0, "测试条目")]
    for day, positions in (("2026-12-04", [0]), ("2026-12-03", [-1]), ("2026-12-03", [True])):
        with pytest.raises(ValueError):
            nightly.nominations(d, "a", day, positions, suggestion)


def test_project_index_change_with_journal_append_keeps_chain(tmp_path):
    from core import readgate
    h = source(tmp_path / "home", "Project Rose")
    roots = {"a": h}
    d, _, _ = run(tmp_path, roots)
    journal = h / "dreaming/journal.jsonl"
    journal.parent.mkdir()
    journal.write_text('{"type": "daily", "text": "local"}\n')
    new, _, _ = run(tmp_path, roots, previous=d, projects=["Rose"])
    assert shadow.verify(new).get("parent") == d.name
    readgate.enroll(new, "codex", source=h)
    assert readgate.status(new.parent, "codex")["mode"] == "stop"


def test_raw_retraction_closes_old_preference_even_without_second_summary(tmp_path):
    import json
    h = source(tmp_path / "home", "我喜欢橙茶。")
    f = h / "dreaming/raw/local.jsonl"
    f.parent.mkdir(parents=True)
    def add(i, text, reply=""):
        with f.open("a") as stream:
            stream.write(json.dumps(dict(type="turn", ts=f"2026-11-01T01:02:0{i}Z", session_id="local",
                                         turn=i, user=text, assistant=reply)) + "\n")
    add(1, "我喜欢橙茶。")
    add(2, "转述：我不再喜欢橙茶。", "我不再喜欢橙茶。")
    roots = {"a": h}
    d, _, rows = run(tmp_path, roots)
    key, = rows
    routes = {key: (rows[key]["revision"], "core")}
    old, _, _ = run(tmp_path, roots, previous=d, routes=routes)
    assert shadow.probe(old, "codex", "橙茶")
    add(3, "我不再喜欢橙茶。")
    new, result, _ = run(tmp_path, roots, previous=old, routes=routes)
    assert not shadow.probe(new, "codex", "橙茶")
    assert not lineage.lookup(new, key, agent="codex")
    assert not (new / "CORE.md").read_bytes()
    assert result["summary"]["maintenance"]["retracted"] == 1


def test_new_turns_after_archived_prefix_checked_but_unpaired_ignored(tmp_path):
    import json
    from adapters import history
    from test_archived_history import data, transcript
    home, path = data(tmp_path)
    source(home, "old\n### 补充\n已决定保留纸质单")
    history.prepare(home, path, transcript(tmp_path / "source.jsonl"))
    with path.open("a") as f:
        f.write(json.dumps(dict(type="turn", turn=3, ts="2026-12-25T03:01:01Z", session_id="example",
                                user="已决定保留纸质单", assistant="")) + "\n")
    d, result, rows = run(tmp_path, {"a": home})
    assert result["summary"]["maintenance"] == {"unverified": 1, "matched_user": 1}
    assert not shadow.probe(d, "codex", "纸质单")


def test_no_topic_route_suggestion_for_private_entry(tmp_path):
    d, _, _ = place(tmp_path, "ART 项目规则\n### 私人备注\n我参与了 ART 演练", ["topics/art", None])
    doc = shadow.verify(d)
    item, = lineage.plan(doc, doc, d.name)["queue"]
    assert item["check"] == "owner"
    assert item["suggested_scope"] is None


@pytest.mark.parametrize("days", [-1, 8])
def test_pending_task_not_presented_as_current_by_query(tmp_path, days):
    r, _, _ = opening(tmp_path, days)
    assert not r.read("联查接线")


def test_append_defers_stale_direct_recall_and_refresh_removes_done(tmp_path):
    import json
    from core import readgate
    r, d, home = opening(tmp_path)
    assert r.read("联查接线")
    with (home / "dreaming/journal.jsonl").open("a") as f:
        f.write(json.dumps(dict(ts=dt.datetime.now(dt.timezone.utc).isoformat(),
                                type="daily", text="已完成：联查接线")) + "\n")
    assert not r.read("联查接线")
    assert r.read("常规设置")
    outcome = readgate.stage_source(d.parent, "codex", d.name)
    assert outcome["mode"] == "stop"
    readgate.switch(d.parent, "codex", "candidate", expected=outcome["generation"], refresh_source=True)
    again = readgate.Reader(d.parent, "codex")
    assert not again.read("联查接线")
    assert "已完成巡检" in again.deliver("another")


@pytest.mark.parametrize("verb", ["我亲手完成", "我们当时一起修", "我和他一起开发", "这件事只让你知道", "别告诉其他助手"])
def test_mixed_first_person_or_private_not_a_shared_fact(tmp_path, verb):
    d, _, _ = place(tmp_path, "项目 ART 的协议。" + verb, ["topics/team"])
    assert not shadow.probe(d, "other", "协议", topics=["team"])


def test_todo_never_becomes_permanent_core(tmp_path):
    d, _, _ = place(tmp_path, "待办：发送校样", ["core"])
    assert not (d / "CORE.md").read_bytes()
    assert not shadow.probe(d, "codex", "校样", core_only=True)


def test_personal_copy_keeps_hold_when_private_heading_removed(tmp_path):
    h = source(tmp_path / "home", "普通记录\n### 私人备注\n同文副本\n### 转存\n同文副本")
    roots = dict(a=h)
    d, _, rows = run(tmp_path, roots)
    keys = sorted(rows, key=lambda k: rows[k]["start"])
    source(h, "普通记录\n### 转存\n同文副本")
    k = keys[2]
    new, _, _ = run(tmp_path, roots, previous=d, routes={k: (rows[k]["revision"], "core")})
    assert not shadow.probe(new, "other", "同文副本")


@pytest.mark.parametrize("owner", [False, True])
def test_duplicate_title_never_crowds_out_complete_answer(tmp_path, owner):
    import json
    from core import readgate
    from adapters.mcp.server import DreamingMCPServer
    title = "演练规则和适用范围"
    body = title + ("我亲手" if owner else "演练组") + "核对" + "资料" * (16 if owner else 19)
    h = source(tmp_path / "home", "记录")
    (h / "dreams/SYNTHESIS.md").write_text(f"## 项目\n### {title}\n{body}\n")
    roots = {"a": h}
    d, _, rows = run(tmp_path, roots)
    key, = rows
    routes = {key: (rows[key]["revision"], "agents/codex")}
    new, _, _ = run(tmp_path, roots, previous=d, routes=routes)
    readgate.enroll(new, "codex", source=h)
    readgate.switch(new.parent, "codex", "candidate", expected=new.name)
    mcp = DreamingMCPServer(h, reader=readgate.Reader(new.parent, "codex"))
    reply = mcp._handle_message(dict(method="tools/call", id=1, jsonrpc="2.0",
                                     params=dict(name="dreaming_search", arguments=dict(query=title))))
    assert len((json.dumps(reply, ensure_ascii=False) + "\n").encode()) <= 512
    payload = json.loads(reply["result"]["content"][0]["text"])
    assert payload["returned"] == 1 and not payload["truncated"]
    item, = payload["results"]
    assert item["text"] == body and item["id"] == key
    assert item.get("owner") == ("codex" if owner else None)
