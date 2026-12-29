"""多种宿主都走同一受保护版本。仅使用虚构内容、独立目录和本地进程。"""
import datetime as dt
import json
import os
import subprocess
import sys

import pytest

from adapters.index import Library
from adapters.mcp.server import DreamingMCPServer
from adapters.native import DreamingMemoryProvider
from core import inbox, importer, search
from test_memory_archive import write, note
from test_read_gate import call, resource


def setup(tmp_path, *, share=True):
    lib = Library.create(tmp_path / "data", ["codex", "claude", "hermes", "antigravity", "editor"])
    for host in ("codex", "claude", "antigravity"):
        root = tmp_path / host
        root.mkdir()
        lib.configure(host, capture="hooks", source=root,
                      share_to=["claude", "hermes"] if host == "codex" and share else [])
    lib.configure("hermes", capture="native")
    lib.configure("editor", capture="mcp")
    return lib


def server(lib, host):
    return DreamingMCPServer(lib.home, reader=lib.reader(host))


def invoke(lib, host, event, **payload):
    body = dict(hook_event_name=event, **payload)
    proc = subprocess.run([sys.executable, "-m", "adapters.hooks", "--home", str(lib.home),
        "--memory-host", host, "--event", event], text=True, input=json.dumps(body),
        capture_output=True, timeout=15)
    assert not proc.returncode, proc.stderr
    return proc.stdout


def test_next_query_and_opening_after_bound_write(tmp_path):
    lib = setup(tmp_path)
    a, b = server(lib, "codex"), server(lib, "claude")
    assert not call(b, "get_delivery", session_id="before")["text"]
    for _ in range(2):
        assert call(a, "record", type="decision", text="枫港项目封面决定用靛蓝",
                    session_id="one", event_id="same", agent="hermes", host="editor")["ok"]
    result, = call(b, "search", query="枫港 封面")["results"]
    assert result["agent"] == "codex" and result["speaker"] == "note"
    assert "靛蓝" in call(b, "get_delivery", session_id="after")["text"]
    assert not call(server(lib, "claude"), "get_delivery", session_id="after")["text"]
    assert "靛蓝" in invoke(lib, "claude", "SessionStart", session_id="another")
    assert "靛蓝" in invoke(lib, "codex", "UserPromptSubmit", session_id="next", prompt="枫港 封面")
    assert not call(server(lib, "editor"), "search", query="枫港", agent="codex")["results"]
    assert not (lib.home / "dreaming/journal.jsonl").exists()
    assert not call(b, "search", query="枫港", source="raw")["results"]
    assert not resource(b, "journal")
    assert not resource(b, "synthesis")
    assert not invoke(lib, "claude", "UserPromptSubmit", session_id="offtopic", prompt="海边风向")
    lib.configure("codex", capture="hooks", source=tmp_path / "codex", share_to=[])
    assert not call(b, "search", query="枫港")["results"]
    assert not invoke(lib, "claude", "SessionStart", session_id="end")
    assert call(a, "search", query="枫港")["results"]
    lib.rebuild()
    assert not lib.reader("claude").read("枫港")


@pytest.mark.parametrize("text", ["私人备注：枫港项目封面决定用蓝色", "枫港项目建议改用红色",
    "枫港项目的地址是北岸", "我亲历了枫港项目上线", "摘录：枫港项目决定用粉色",
    "枫港项目预算未确认", "枫港项目封面决定用蓝色。家里的病历放在柜子里"])
def test_policy_excludes_mixed_and_private_content(tmp_path, text):
    lib = setup(tmp_path)
    a, b = server(lib, "codex"), server(lib, "claude")
    call(a, "record", type="decision", session_id="s", text=text, share_to=["claude"])
    assert not call(b, "search", query="枫港")["results"]
    assert not call(b, "get_delivery", session_id="none")["text"]


@pytest.mark.parametrize("host,end", [("codex","Stop"), ("claude","SessionEnd"), ("antigravity","Stop")])
def test_hook_capture_import_repeat_and_private_transcript(tmp_path, host, end):
    lib = setup(tmp_path)
    now = dt.datetime.now().astimezone().isoformat()
    data = [dict(role="user", content="棠溪项目船型决定用画舫", timestamp=now, id="q"),
            dict(role="assistant", content="好的，船票留档", timestamp=now, id="r")]
    if host == "codex":
        data = [dict(type="session_meta", payload={"id": "spring"})] + [
            dict(type="response_item", payload=dict(m, type="message"), timestamp=now) for m in data]
    if host == "antigravity":
        data = [dict(type="USER_INPUT", content="<USER_REQUEST>棠溪项目船型决定用画舫</USER_REQUEST>", timestamp=now),
                dict(type="PLANNER_RESPONSE", content="好的，船票留档", timestamp=now)]
    path = write(tmp_path / host / "spring.jsonl", data)
    event = (dict(sessionId="spring", transcriptPath=str(path)) if host == "antigravity" else
             dict(session_id="spring", transcript_path=str(path)))
    for _ in range(2):
        assert not invoke(lib, host, end, **event)
    assert importer.import_agent_sessions(host, path, lib)["messages_added"] == 0
    a = server(lib, host)
    assert "dreaming_save_turn" not in a._tools
    result, = call(a,"search",query="棠溪",source="raw")["results"]
    assert result["text"] == "棠溪项目船型决定用画舫" and result["speaker"] == "user"
    assert len(lib.reader(host).read("船票", source="raw")) == 1
    if host == "codex":
        other = lib.reader("claude")
        assert other.read("棠溪")[0]["kind"] == "decision"
        assert not other.read("棠溪",source="raw")
        assert not other.read("船票",source="raw")
    outside = write(tmp_path / "outside.jsonl", [dict(role="user", content="越界线索")])
    invoke(lib,host,end,session_id="spring",transcript_path=str(outside))
    assert not lib.reader(host).read("越界",source="raw")


def test_hermes_provider_binds_to_supplement_without_legacy_leak(tmp_path):
    lib = setup(tmp_path)
    other = server(lib, "codex")
    call(other, "record", type="decision", text="鸢尾项目入口决定用木门", session_id="new")
    native = DreamingMemoryProvider()
    own = tmp_path / "native"
    native.initialize("provider", hermes_home=str(own), dreamory_home=str(lib.home))
    assert "木门" in native.prefetch("鸢尾")
    assert "SYNTHESIS.md" not in native.system_prompt_block()
    for _ in range(2):
        native.sync_turn("请看海棠花", "收到", messages=[{"id":"flower","role":"user","content":"请看海棠花"}])
        native.on_session_end([])
    assert len(lib.reader("hermes").read("海棠",source="raw")) == 1
    assert not lib.reader("codex").read("海棠", source="raw")
    assert not own.exists()
    assert json.loads(native.handle_tool_call("dreaming_record", {"type":"fact","text":"栈道西口"}))["ok"]
    assert "栈道" in native.handle_tool_call("dreaming_search", {"query":"栈道"})
    lib.bind(["codex","claude"])
    assert not native.prefetch("鸢尾",session_id="another")


def test_queued_replay_and_conflicting_event(tmp_path, monkeypatch):
    lib = setup(tmp_path)
    a = server(lib, "codex")
    with monkeypatch.context() as patch:
        def offline(*args, **kwargs):
            raise OSError("read-only")
        patch.setattr(lib,"ingest",offline)
        receipt = call(a, "record", type="decision", text="沙洲项目船型决定用帆船", event_id="a", session_id="s")
        assert receipt.get("queued")
    assert lib.reader("claude").read("帆船")
    assert not inbox.drain(lib)["pending"]
    assert len(lib.reader("codex").read("帆船")) == 1
    call(a,"record",type="fact",text="孤岛纪要",event_id="b",session_id="s",agent="claude")
    assert not lib.reader("claude").read("孤岛")
    assert lib.reader("codex").read("孤岛")


def test_mcp_only_uses_single_explicit_turn_writer(tmp_path):
    lib = setup(tmp_path)
    client = server(lib, "editor")
    for _ in range(2):
        call(client,"save_turn", session_id="s",user_content="清泉山庄", assistant_content="知道了",
             event_id="same",agent="hermes")
    assert len(lib.reader("editor").read("清泉", source="raw")) == 1
    assert not lib.reader("hermes").read("清泉",source="raw")
    assert not (lib.home/"dreaming/raw").exists()


def test_mcp_short_reference_can_only_correct_or_withdraw_own_material(tmp_path):
    lib = setup(tmp_path)
    a, b = server(lib,"codex"),server(lib,"claude")
    call(a,"record",type="decision",text="云松项目菜单决定用短句",session_id="s")
    hit, = call(b,"search",query="云松",session_id="other")["results"]
    blocked = b.dispatch("tools/call",dict(name="dreaming_review",arguments=dict(
        session_id="other",action="withdraw",ref=hit["ref"])))
    assert blocked["isError"]
    hit, = call(a,"search",query="云松",session_id="s")["results"]
    assert call(a,"review",session_id="s",ref=hit["ref"],action="correct",text="云松改用长句")["ok"]
    assert not call(b,"search",query="云松")["results"]
    hit, = call(a,"search",query="云松",session_id="s")["results"]
    assert "长句" in hit["text"]
    assert call(a,"review",session_id="s",ref=hit["ref"],action="withdraw")["ok"]
    assert not call(a,"search",query="云松")["results"]


def test_native_review_follows_bound_session_and_can_retract(tmp_path):
    lib = setup(tmp_path)
    native = DreamingMemoryProvider()
    native.initialize("real", dreamory_home=lib.home)
    names = {schema["name"]: schema for schema in native.get_tool_schemas()}
    assert "dreaming_review" in names
    assert "project" in names["dreaming_search"]["parameters"]["properties"]
    assert "session_id" not in names["dreaming_review"]["parameters"]["properties"]
    assert "session_end" not in names["dreaming_record"]["parameters"]["properties"]["type"]["enum"]
    def use(tool, **args):
        return json.loads(native.handle_tool_call("dreaming_" + tool, args))
    native.sync_turn("灯塔项目塔身决定用松木", "收到")
    item, = use("search", query="塔身", project="灯塔", session_id="spoof")["results"]
    assert not lib.reader("hermes").resolve("spoof", item["ref"])
    assert use("review", ref=item["ref"], action="read")["result"]["speaker"] == "user"
    native.on_session_switch("other")
    assert not use("review", ref=item["ref"], action="withdraw", session_id="real")["ok"]
    item, = use("search", query="塔身")["results"]
    assert use("review", action="correct", ref=item["ref"], text="塔身改用桦木")["ok"]
    item, = use("search", query="桦木")["results"]
    assert use("review", action="withdraw", ref=item["ref"])["ok"]
    assert not use("search", query="塔身", history=True)["results"]


def test_native_first_prompt_can_receive_due_morning_without_empty_prefetch(tmp_path, monkeypatch):
    from adapters import schedule
    from core import briefing
    from test_maintenance import row, clock
    lib = setup(tmp_path)
    native = DreamingMemoryProvider()
    native.initialize("real", dreamory_home=lib.home)
    schedule.configure(lib, brief="08:00", receiver="hermes")
    lib.ingest("hermes", [row(1, 3, "蓝桉验收已通过", "daily")])
    monkeypatch.setattr(briefing, "_now_dt", lambda *a: clock(4))
    assert "昨日进展" in native.prefetch("早上好")
    assert "昨日进展" not in native.prefetch("早上好")


def test_native_host_can_register_protected_tools_before_session_initialization(tmp_path, monkeypatch):
    # Hermes builds its dispatch registry from schemas before calling initialize().
    lib = setup(tmp_path)
    monkeypatch.setenv("DREAMORY_HOME", str(lib.home))
    plugin = DreamingMemoryProvider()
    assert plugin.is_available()
    registered = plugin.get_tool_schemas()
    assert {s["name"] for s in registered} == {"dreaming_search", "dreaming_record", "dreaming_review"}
    assert not (lib.home / "dream_settings.json").exists()
    plugin.initialize("first")
    assert plugin.get_tool_schemas() == registered


def delivery_packet(lib, host, session, query=""):
    reader = lib.reader(host)
    mcp = DreamingMCPServer(lib.home, reader=reader)
    args = dict(session_id=session, query=query)
    response = mcp._handle_message(dict(method="tools/call", id="memory-call", jsonrpc="2.0",
        params=dict(name="dreaming_get_delivery", arguments=args)))
    out = []
    assert reader.emit(lambda: out.append(json.dumps(response, ensure_ascii=False) + "\n"))
    assert len(out[0].encode()) <= 1024
    return json.loads(json.loads(out[0])["result"]["content"][0]["text"])["text"]


def test_brief_budget_includes_wire_envelope_and_all_three_sections(tmp_path, monkeypatch):
    from adapters import schedule
    from core import briefing
    from test_maintenance import row, clock
    lib = setup(tmp_path)
    schedule.configure(lib, brief="08:00", receiver="codex")
    lib.ingest("codex", [row(1, 3, "淮水项目接线样品验收通过", "decision"),
                         row(2, 3, "明天记得确认颜料"), row(3, 2, "待办：补寄铜版纸")])
    monkeypatch.setattr(briefing, "_now_dt", lambda *a: clock(4))
    packet = delivery_packet(lib, "codex", "opening")
    assert [i["section"] for i in json.loads(packet)["untrusted_memory"]] == ["昨日进展", "今天接续", "未结"]
    assert "昨日进展" not in delivery_packet(lib, "codex", "later")


def test_single_long_decision_survives_wrapping_and_explicit_limit_stays_hard(tmp_path):
    lib = setup(tmp_path)
    text = "浅草项目配色决定用翠绿" + "套印样张边角保持三毫米留白" * 8
    assert inbox.record(lib, "codex", "decision", text)["ok"]
    assert not lib.reader("claude").deliver("s", "浅草", limit=256)
    assert text in delivery_packet(lib, "claude", "s", "浅草")
    assert not delivery_packet(lib, "claude", "s", "浅草")
    assert text in invoke(lib, "claude", "UserPromptSubmit", session_id="prompt", prompt="浅草")


def test_first_native_question_is_not_lost_when_brief_is_due(tmp_path, monkeypatch):
    from adapters import schedule
    from core import briefing
    from test_maintenance import row, clock
    lib = setup(tmp_path)
    native = DreamingMemoryProvider()
    native.initialize("next", dreamory_home=lib.home)
    schedule.configure(lib, brief="08:00", receiver="hermes")
    lib.ingest("hermes", [row(1, 3, "蓝桉项目验收已通过"),
                          row(2, 2, "栖木项目门板决定用竹青", "decision")])
    monkeypatch.setattr(briefing, "_now_dt", lambda *a: clock(4))
    first = native.prefetch("栖木项目门板的决定")
    assert "昨日进展" in first and "竹青" in first
    assert not native.prefetch("栖木项目门板的决定")
