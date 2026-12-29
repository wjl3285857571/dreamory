import datetime as dt
import json

import pytest

from adapters.index import Library
from core import importer
from test_memory_archive import write, note


def catalog(tmp_path):
    lib=Library.create(tmp_path, ["sender","receiver"])
    first=note("松影项目手柄决定用榉木","1")
    items = [first, note("松影项目封面决定用紫色","2"),
             note("石岸项目手柄决定用红木","3")]
    for uid in lib.ingest("sender",items)["ids"]:
        lib.change(uid,"share",hosts=["receiver"])
    return lib


@pytest.mark.parametrize("query",["这次需要复核松影项目手柄", "请帮我查一下松影项目的手柄现在用什么？",
                                  "松影项目手柄是怎么定的", "关于松影项目手柄，最新决定是什么"])
def test_subject_followup_is_specific_across_projects(tmp_path,query):
    lib=catalog(tmp_path)
    hit,=lib.reader("receiver").read(query,fuzzy=True)
    assert "榉木" in hit["text"] and hit["agent"]=="sender"


def test_newest_respects_terms_and_selects_matching_passage(tmp_path):
    lib=catalog(tmp_path)
    lib.ingest("receiver",[note("帐篷扎营\n松影项目手柄测试通过","4","2026-04-11")])
    rows = lib.reader("receiver").read("松影 手柄",sort="newest")
    assert len(rows)==2
    assert rows[0]["text"]=="松影项目手柄测试通过" and "榉木" in rows[1]["text"]


def test_lexical_variant_narrows_project_property(tmp_path):
    lib=catalog(tmp_path)
    lib.ingest("sender",[note("松影项目发布定为周六","5")])
    r=lib.reader("sender")
    assert not r.read("松影项目上线",fuzzy=False)
    match,=r.read("松影项目上线",fuzzy=True)
    assert "发布" in match["text"]
    assert not r.read("远原项目的手柄呢",fuzzy=True)
    assert not r.read("松影项目的邮编",fuzzy=True)


def test_raw_preserves_user_content_excludes_tools(tmp_path):
    lib=Library.create(tmp_path/"local",["codex"])
    text="供参考的长代码\n" + chr(96)*3 + "\n" + "折线图\n"*13 + chr(96)*3 + "\n结束。"
    file = write(tmp_path/"export.jsonl",[dict(type="response_item",payload=dict(type="message",role="user",
             content=[dict(type="input_text",text=text),dict(type="tool_result",text="工具噪音")]))])
    assert importer.import_agent_sessions("codex",file,lib)["messages_added"]==1
    hit,=lib.reader("codex").read("长代码",source="raw",sid="s")
    item=lib.reader("codex").resolve("s",hit["ref"])
    assert item["text"]==text


def test_date_only_query_and_time_range_without_keywords(tmp_path):
    lib=catalog(tmp_path)
    r=lib.reader("receiver")
    assert len(r.read("回顾一下2026-04-08发生了什么？"))==3
    assert len(r.read("",since="2026-04-08T02:00:00Z",until="2026-04-08T03:00:00Z"))==3
    assert not r.read("回顾一下2026-04-09发生了什么？")


def test_query_cannot_answer_itself_or_reclassify_proposal(tmp_path):
    lib=catalog(tmp_path)
    lib.ingest("receiver",[dict(note("这次需要复核松影项目手柄","1"),speaker="user",kind="raw"),
                           dict(note("建议松影项目手柄换成松木","2"),speaker="user",kind="raw")])
    r=lib.reader("receiver")
    assert "榉木" in r.read("这次需要复核松影项目手柄",fuzzy=True)[0]["text"]
    assert not r.read("松木")


def test_next_dated_update_does_not_hide_the_current_fact_or_reopen_withdrawn_state(tmp_path):
    import datetime as dt
    lib = Library.create(tmp_path / "local", ["primary", "observer"])
    now = dt.datetime.now().astimezone()
    then = now + dt.timedelta(days=3)
    ids = lib.ingest("primary", [note("林海项目护栏决定用竹子", "old", now.isoformat()),
                                 note("林海项目护栏改用石材", "new", then.isoformat())])["ids"]
    for uid in ids:
        lib.change(uid, "share", hosts=["observer"])
    for host in ("primary", "observer"):
        assert [i["text"] for i in lib.reader(host).read("护栏", now=now)] == ["林海项目护栏决定用竹子"]
        assert [i["text"] for i in lib.reader(host).read("护栏", now=then)] == ["林海项目护栏改用石材"]
    assert "竹子" in (lib.root / "LongTerm.md").read_text()
    lib.change(ids[1], "withdraw")
    assert not lib.reader("primary").read("护栏", now=then)


@pytest.mark.parametrize("query", ["还有哪些待办？", "还有什么没做完", "未结事项", "待办清单", "没完成的任务"])
def test_open_intent_retrieves_old_tasks_without_mistaking_a_plan_for_completion(tmp_path, query):
    lib = Library.create(tmp_path / "local", ["a", "b"])
    lib.ingest("a", [note("下周要清点底片", "open", "2020-01-01"),
                     note("待办：核对瓷器", "old", "2020-01-02"),
                     note("已完成：核对瓷器", "done", "2020-01-03"),
                     note("已取消：整理书架", "closed", "2020-01-04"),
                     note("待办清单不包含这条说明", "unrelated", "2020-01-04")])
    lib.ingest("b", [note("待办：整理画册", "b", "2020-01-01")])
    hit, = lib.reader("a").read(query, fuzzy=True)
    assert hit["state"] == "open" and "底片" in hit["text"]
    assert not lib.reader("a").deliver("today")


def test_corrected_raw_and_unrelated_evidence_cannot_act_as_verbatim_quote(tmp_path):
    lib = Library.create(tmp_path / "local", ["a", "b"])
    uid, = lib.ingest("a", [dict(note("云帆项目题签决定用黑墨", "1"), kind="raw", speaker="user")])["ids"]
    lib.change(uid, "correct", text="云帆项目题签决定用朱砂")
    r = lib.reader("a")
    assert r.read("题签")[0]["speaker"] == "summary"
    assert not r.read("题签的原话", source="longterm")
    assert not r.read("题签的原话", source="daily")
    assert not r.read("题签", source="raw", history=True)


def test_provenance_explicit_quote_filter_and_latest_question(tmp_path):
    lib = Library.create(tmp_path / "local", ["a", "b"])
    records = [dict(note(text, str(i)), kind="raw", speaker=who) for i, (who, text) in enumerate([
        ("user", "山城项目样章决定用楷书"), ("assistant", "山城项目样章我会照办"),
        ("user", "山城项目印章决定用篆书")])]
    lib.ingest("a", records)
    r = lib.reader("a")
    one, = r.read("山城项目的样章最新决定是什么？", fuzzy=True)
    assert "楷书" in one["text"] and one["speaker"] == "user"
    item, = r.read("我关于山城项目样章的原话是什么？", fuzzy=True)
    assert "楷书" in item["text"] and item["speaker"] == "user"
    assert not r.read("山城项目的包装最新决定是什么？", fuzzy=True)


def test_joint_conversational_decision_intent_ignores_confirmation_reply(tmp_path):
    lib = Library.create(tmp_path / "local", ["first"])
    lib.ingest("first", [dict(note(text, str(i), day), kind="raw", speaker=speaker)
        for i, (speaker, day, text) in enumerate([
            ("user", "2025-04-01", "雪岭项目护套决定用黄铜"),
            ("assistant", "2025-04-01", "雪岭项目护套的纹路已登记。"),
            ("user", "2025-04-02", "雪岭项目护套改用白银"),
            ("user", "2025-04-02", "雪岭项目夹扣决定用不锈钢")])])
    r = lib.reader("first")
    for q in ("雪岭项目护套的最新决定", "帮忙回忆一下雪岭项目护套的决定"):
        hit, = r.read(q, fuzzy=True)
        assert hit["text"] == "雪岭项目护套改用白银"
    assert r.read("雪岭项目护套的纹路", source="raw")[0]["speaker"] == "assistant"


def test_joint_incomplete_action_without_task_keyword(tmp_path):
    lib = Library.create(tmp_path / "local", ["first"])
    lib.ingest("first", [note("还得打印名片", "1", "2025-01-05"),
                         note("已取消：清洗杯子", "2", "2025-01-01")])
    hit, = lib.reader("first").read("我还有哪些事情没有做完？", fuzzy=True)
    assert hit["state"] == "open" and "打印" in hit["text"]


@pytest.mark.parametrize("query,expected", [
    ("能帮我查查雪松项目的杯套吗？", {"1", "2"}),
    ("我之前说的雪松项目杯套原句", {"1"}),
    ("助手之前提到尺寸的原话", {"2"}),
    ("雪松项目的杯套最后怎么定的？", {"1"}),
    ("还有啥待处理的事？", {"3"}),
    ("请帮我看看还有哪些待处理的任务", {"3"}),
])
def test_joint_quoted_speakers_and_pending_questions(tmp_path, query, expected):
    lib = Library.create(tmp_path / "local", ["first"])
    samples = {"1": ("user", "雪松项目杯套决定用亚麻"),
               "2": ("assistant", "雪松项目杯套的尺寸记好了。"),
               "3": ("user", "回头记得检查画板")}
    lib.ingest("first", [dict(note(text, key), kind="raw", speaker=speaker)
                         for key, (speaker, text) in samples.items()])
    hits = lib.reader("first").read(query, fuzzy=True)
    assert {(i["speaker"], i["text"]) for i in hits} == {samples[key] for key in expected}


@pytest.mark.parametrize("prefix", ["助手说的", "你说过的", "我说的", "我说过的"])
def test_short_quote_question_keeps_the_speaker_but_not_the_possessive(tmp_path, prefix):
    lib = Library.create(tmp_path / "local", ["writer"])
    lib.ingest("writer", [dict(note(text, role), speaker=role, kind="raw") for role, text in (
        ("user", "铜纸已经留样。"), ("assistant", "彩墨也留样了。"))])
    hit, = lib.reader("writer").read(prefix + "留样原话", fuzzy=True)
    assert hit["speaker"] == ("user" if prefix.startswith("我") else "assistant")


@pytest.mark.parametrize("literal", ["现在走", "之前呢", "目前好", "过去了"])
def test_spoken_prefix_belongs_to_a_short_verbatim_statement(tmp_path, literal):
    lib = Library.create(tmp_path / "local", ["writer"])
    stamp = "2026-03-01T11:00:00+08:00"
    lib.ingest("writer", [dict(note(text, role, stamp), speaker=role, kind="raw") for role, text in (
        ("user", literal), ("assistant", "你说" + literal))])
    reader = lib.reader("writer")
    options = dict(source="raw", history=True, since=stamp, until=stamp)
    hit, = reader.read("我说的" + literal + "原话", **options)
    assert hit["text"] == literal and hit["speaker"] == "user"
    assert {r["speaker"] for r in reader.read(literal, **options)} == {"user", "assistant"}


@pytest.mark.parametrize("reverse", [False, True])
def test_equal_relevance_uses_evidence_order_not_random_filenames(tmp_path, monkeypatch, reverse):
    from core import memory
    lib = Library.create(tmp_path / "local", ["writer"])
    words = "露台的木槿开花了"
    ids = iter(sorted([memory.new_id(), memory.new_id()], reverse=reverse))
    with monkeypatch.context() as patch:
        patch.setattr(memory, "new_id", lambda: next(ids))
        lib.ingest("writer", [dict(note(words, day, day), kind="raw", speaker="user")
                              for day in ("2026-07-06", "2026-07-07")])
    for rebuild in (False, True):
        if rebuild:
            lib.rebuild()
        hits = lib.reader("writer").read(words, source="raw", history=True)
        assert [r["ts"] for r in hits] == ["2026-07-07", "2026-07-06"]


def test_common_word_candidates_do_not_multiply_permissions_by_fts_hits(tmp_path):
    from core import catalog as index

    lib = Library.create(tmp_path, ["alpha", "bravo"])
    n = 320
    for host in ("alpha", "bravo"):
        lib.ingest(host, [dict(note(f"样本卡 sample{i:06d}", str(i)), kind="raw",
                               speaker="user", agent=host) for i in range(n)])
    # Count SQLite instructions, not wall time. There are 640 term hits but only 320 grants.
    ticks = 0

    def count():
        nonlocal ticks
        ticks += 1

    with lib.view() as (_, db):
        db.set_progress_handler(count, 1000)
        try:
            rows = list(index._candidates(db, "alpha", {"样本", "本卡"}, "raw", None,
                                          None, None, None, True, False, "2026-04-09"))
        finally:
            db.set_progress_handler(None, 0)
    assert len(rows) == n and all(row["owner"] == "alpha" for row in rows)
    assert ticks < n


def test_equal_coverage_does_not_compare_every_pair_of_records():
    from core import shadow

    checks = 0

    class Key(int):
        def __ne__(self, other):
            nonlocal checks
            checks += 1
            return super().__ne__(other)

    n = 200
    notes = [(Key(i), "", "松枝 纸张") for i in range(n)]
    hits = list(shadow._rank("松枝 纸张 裁切", notes))
    assert [key for key, _, _ in hits] == list(range(n))
    assert checks < n * 4


def test_coverage_suppresses_a_weaker_passage_only_across_records():
    from core import shadow

    full, partial = "松枝 纸张 裁切", "松枝 纸张"
    note = (1, "", full + "\n" + partial)
    assert [hit[2] for hit in shadow._rank(full, [note])] == [full, partial]
    hits = list(shadow._rank(full, [note, (2, "", full)]))
    assert hits == [(1, "", full), (2, "", full)]
