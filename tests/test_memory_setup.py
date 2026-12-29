import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from adapters.cli import main
from adapters.index import Library
from core import linker
from test_memory_archive import write


def run(capsys, home, *args):
    status = main([*args, "--home", str(home)])
    return status, json.loads(capsys.readouterr().out)


@pytest.fixture
def profile(tmp_path, monkeypatch):
    home = tmp_path / "profile with space"
    monkeypatch.setenv("HOME", str(home))
    for env in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "HERMES_HOME", "DREAMORY_HOME", "DREAMING_HOME"):
        monkeypatch.delenv(env, raising=False)
    for root in linker._agent_roots(home).values():
        root.mkdir(parents=True)
    return home


def test_discovery_without_transcript_access_then_selected_setup(profile, capsys, monkeypatch):
    memory = profile / "memory"
    src = write(profile / ".codex/sessions/june.jsonl", [dict(role="user", content="青莲苗圃")])
    before = {x for x in profile.rglob("*")}
    original_open = Path.open

    def guard(path, *a, **kw):
        if path == src:
            pytest.fail("read before selection")
        return original_open(path, *a, **kw)
    with monkeypatch.context() as patch:
        patch.setattr(Path,"open",guard)
        _, info = run(capsys, memory, "discover")
        assert not memory.exists() and before == {x for x in profile.rglob("*")}
        assert info["capabilities"]["codex"]["status"] == "not_selected"
        assert info["capabilities"]["hermes"]["mode"] == "supplement"
        assert not info["schedule"]["enabled"]
    code, result = run(capsys, memory, "setup", "codex", "claude", "--history", "codex",
                       "--share-decisions","codex=claude")
    assert code == 0
    assert result["hosts"]["codex"]["history"] in ("queued", "ready")
    assert result["hosts"]["claude"]["history"] == "not_selected"
    assert result["hosts"]["codex"]["verification"] == "config_only"
    assert "codex" in (profile / ".codex/hooks.json").read_text()
    assert not (profile / ".hermes/config.yaml").exists()
    assert not (profile / ".gemini/config/hooks.json").exists()


def test_additive_setup_idempotent_unlink_preserves_third_party_and_native(profile,capsys):
    memory = profile / "My notes"
    third = {"matcher":"", "hooks":[{"type":"command","command":"test-tool only"}]}
    settings = {"autoMemoryEnabled": True, "hooks":{"Stop":[third]}, "theme":"warm"}
    files = {".claude/settings.json":settings, ".claude.json":{"mcpServers":{"other":{"command":"example"}}},
             ".gemini/config/hooks.json":{"other":{"Stop":[{"type":"command","command":"third"}]}},
             ".codex/hooks.json":{"hooks":{"UserPromptSubmit":[third]}}}
    for name,obj in files.items():
        path = profile / name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps(obj))
    (profile / ".codex/config.toml").write_text("[features]\nmemories = true\n")
    (profile / ".hermes/config.yaml").write_text("memory:\n  provider: builtin\nmcp_servers:\n  other:\n    command: other\n")
    for _ in range(2):
        code, data = run(capsys,memory,"setup","codex","claude","antigravity","hermes")
        assert not code, data
    assert data["hosts"]["hermes"]["mode"] == "supplement"
    assert "provider: builtin" in (profile / ".hermes/config.yaml").read_text()
    conf = json.loads((profile / ".claude/settings.json").read_text())
    assert conf["autoMemoryEnabled"] is True and len(conf["hooks"]["Stop"]) == 2
    assert "SessionEnd" in conf["hooks"]
    conf["theme"] = "cool"
    (profile / ".claude/settings.json").write_text(json.dumps(conf))
    files[".claude/settings.json"]["theme"]="cool"
    assert (profile / ".codex/config.toml").read_text().count("mcp_servers.dreamory]") == 1
    cmd = json.loads((profile / ".claude.json").read_text())["mcpServers"]["dreamory"]
    assert cmd["args"].count("--memory-host")==1
    payload = dict(jsonrpc="2.0", id=1, method="tools/list")
    r = subprocess.run([cmd["command"],*cmd["args"]],input=json.dumps(payload)+"\n", text=True,
                       cwd=profile, capture_output=True,timeout=10)
    assert r.returncode == 0, r.stderr
    assert "dreaming_save_turn" not in str(json.loads(r.stdout))
    assert run(capsys,memory,"unlink","--all")[0] == 0
    for name, expected in files.items():
        assert json.loads((profile / name).read_text())==expected
    assert (profile / ".codex/config.toml").read_text()=="[features]\nmemories = true\n"
    assert (profile / ".hermes/config.yaml").read_text()=="memory:\n  provider: builtin\nmcp_servers:\n  other:\n    command: other\n"
    assert not (profile / ".gemini/config/mcp_config.json").exists()
    assert Library(memory)._head()["hosts"] == []
    assert not list(profile.rglob("*.bak*"))


def test_custom_log_only_and_manual_are_not_advertised_as_realtime(profile,capsys):
    memory = profile / "notes"
    data = profile / "log-dir"
    write(data / "one.jsonl", [dict(role="user",content="山楂风铃")])
    code, info = run(capsys,memory,"setup","viewer","limited","--log",f"viewer={data}")
    assert not code
    assert info["hosts"]["viewer"]["latency"] == "on_sync"
    assert info["hosts"]["limited"]["latency"] == "manual"
    assert info["hosts"]["limited"]["opening"] == "unavailable"
    assert not run(capsys,memory,"sync")[0]
    assert Library(memory).reader("viewer").read("山楂")
    assert not Library(memory).reader("limited").read("山楂")


def test_config_error_does_not_overwrite_existing_file_or_claim_full_connection(profile,capsys):
    memory = profile / "notes"
    path = profile / ".claude/settings.json"
    path.write_text("not valid")
    code, info = run(capsys,memory,"setup","claude")
    assert code != 0 and info["hosts"]["claude"]["status"] == "blocked"
    assert path.read_text()=="not valid"
    assert not (profile / ".claude.json").exists()
    assert not Library(memory)._head()["hosts"]


def test_missing_host_reports_authorization_path(profile,capsys):
    path = profile / ".codex"
    path.rename(profile / "other")
    _, info = run(capsys,profile / "notes","setup","codex")
    assert info["hosts"]["codex"]["status"] == "not_found"
    assert info["hosts"]["codex"]["guidance"]
    assert not path.exists()


def test_trusted_maintenance_cli_rebuild_restore(profile,capsys):
    memory = profile / "notes"
    assert run(capsys,memory,"setup","codex")[0] == 0
    lib = Library(memory)
    path = write(profile / ".codex/sessions/product.jsonl",[dict(role="user", content="云塔演练")])
    assert run(capsys,memory,"import","codex","--source",str(path))[1]["messages_added"] == 1
    args = ("search","云塔","--memory-host","codex","--source","raw")
    assert run(capsys,memory,*args)[1]["hits"] == 1
    assert not run(capsys,memory,"search","云塔")[1]["results"]
    lib.index.unlink()
    assert run(capsys,memory,"memory","rebuild")[1]["records"] == 1
    backup = profile / "independent"
    proof = run(capsys,memory,"memory","snapshot","--path",str(backup))[1]["proof"]
    restored = profile / "trial"
    assert not run(capsys,restored,"memory","restore","--path",str(backup),"--proof",proof)[0]
    assert run(capsys,restored,*args)[1]["hits"] == 1


def test_unmanaged_existing_dreamory_block_is_not_adopted(profile, capsys):
    memory = profile / "notes"
    from adapters.connect import _cmd
    command, *args = _cmd("mcp", memory, "claude")
    original = json.dumps({"mcpServers":{"dreamory":{"command":command,"args":args}}})
    p = profile / ".claude.json"
    p.write_text(original)
    assert run(capsys, memory, "setup", "claude")[0]
    assert not (profile / ".claude/settings.json").exists()
    assert p.read_text() == original


def test_doctor_reports_missing_hook_without_repair(profile, capsys):
    home = profile / "dream"
    assert not run(capsys, home, "setup", "codex")[0]
    code, result = run(capsys, home, "doctor", "--hosts")
    assert not code and result["hosts"]["codex"]["verification"] == "config_only"
    file = profile / ".codex/hooks.json"
    file.write_text("{}")
    code, result = run(capsys, home, "doctor", "--hosts")
    assert code and result["hosts"]["codex"]["status"] == "drift"
    assert file.read_text() == "{}"


def test_manifest_failure_can_be_retried_without_second_hook(profile, capsys, monkeypatch):
    home = profile / "dream"
    def offline(*a, **kw):
        raise OSError("unavailable")
    with monkeypatch.context() as patch:
        patch.setattr(linker, "save_manifest", offline)
        assert run(capsys, home, "setup", "codex")[0]
    assert not (profile / ".codex/hooks.json").exists()
    assert not run(capsys, home, "setup", "codex")[0]
    assert not run(capsys, home, "unlink", "codex")[0]
    assert not (profile / ".codex/config.toml").exists()


def test_own_config_changed_does_not_touch_replacement(profile, capsys):
    home = profile / "dream"
    assert not run(capsys, home, "setup", "claude")[0]
    file = profile / ".claude/settings.json"
    cfg = json.loads(file.read_text())
    cfg["hooks"]["Stop"][0]["hooks"][0]["command"] = "custom delegate"
    file.write_text(json.dumps(cfg))
    assert run(capsys, home, "unlink", "claude")[0]
    assert json.loads(file.read_text()) == cfg
    assert not Library(home)._head()["hosts"]


def test_health_only_reports_ports_used_and_resets_on_relink(profile, capsys):
    from test_connected_memory import invoke, server
    from test_read_gate import call
    home = profile / "book"
    assert not run(capsys,home,"setup","claude")[0]
    def check():
        return run(capsys,home,"doctor","--hosts")[1]["hosts"]["claude"]
    assert check()["verification"] == "config_only"
    lib=Library(home)
    client = server(lib,"claude")
    client.dispatch("initialize",{})
    assert check()["verification"] == "partial"
    call(client,"search",query="远洋")
    invoke(lib,"claude","SessionStart",session_id="page")
    assert "opening" in check()["observed"] and "capture" not in check()["observed"]
    file = write(profile/".claude/projects/page.jsonl",[dict(role="user",content="远洋海岛")])
    invoke(lib,"claude","SessionEnd",session_id="page",transcript_path=str(file))
    assert check()["verification"]=="ports_observed"
    assert not run(capsys,home,"unlink","claude")[0]
    assert not run(capsys,home,"setup","claude")[0]
    assert check()["verification"]=="config_only"


def test_hermes_history_export_does_not_displace_supplement(profile,capsys):
    home=profile/"notes"
    file=write(profile/"exchange/history.jsonl",[dict(id="first",messages=[
        dict(role="system",content="机密配置"),dict(role="user",content="贝母风铃",timestamp=1775347200),
        dict(role="assistant",content="风铃收到了",timestamp=1775347280),
        dict(role="tool",content="私人资料")])])
    code,info=run(capsys,home,"setup","hermes","--export",f"hermes={file}")
    assert not code and info["hosts"]["hermes"]["capture"]=="mcp"
    assert "dreamory" in (profile/".hermes/config.yaml").read_text()
    assert not run(capsys,home,"sync")[0]
    lib=Library(home)
    items=lib.reader("hermes").read("风铃",source="raw")
    assert len(items)==2 and all(i["ts"].startswith("2026-04-05T") for i in items)
    assert not lib.reader("hermes").read("资料",source="raw")
    assert run(capsys,home,"doctor","--hosts")[1]["hosts"]["hermes"]["history"]=="ready"


def test_unlink_keeps_new_siblings_and_existing_empty_fields(profile,capsys):
    home=profile/"memory"
    original={"hooks":{"Stop":[]},"flag":False}
    (profile/".claude/settings.json").write_text(json.dumps(original))
    (profile/".claude.json").write_text('{"mcpServers":{}}')
    assert not run(capsys,home,"setup","hermes","claude")[0]
    path=profile/".hermes/config.yaml"
    with path.open("a") as out:
        out.write("  other:\n    command: helper\n")
    assert not run(capsys,home,"unlink","--all")[0]
    assert path.read_text()=="mcp_servers:\n  other:\n    command: helper\n"
    assert json.loads((profile/".claude/settings.json").read_text())==original
    assert json.loads((profile/".claude.json").read_text())=={"mcpServers":{}}


@pytest.mark.parametrize("original", ["mcp_servers: {}\n","mcp_servers:\n    auxiliary: {}\n",
                                      "mcp_servers:\n  other: yes\nmcp_servers: {}\n",
                                      "memory:\n  provider: dreamory\n"])
def test_conflicting_hermes_settings_remain_untouched(profile,capsys,original):
    home=profile/"library-app"
    path=profile/".hermes/config.yaml"
    path.write_text(original)
    assert run(capsys,home,"setup","hermes")[0]
    assert path.read_text()==original


def test_invalid_setup_cannot_leak_partial_bindings(profile,capsys):
    home=profile/"library-app"
    assert run(capsys,home,"setup","claude","--brief-at","12:88","--receive","claude")[0]
    assert not (profile/".claude/settings.json").exists()
    assert run(capsys,home,"setup","codex","--share-decisions","codex=other")[0]
    assert not (profile/".codex/config.toml").exists()


def test_unbound_legacy_apis_cannot_read_or_capture_in_managed_mode(profile,capsys):
    from adapters.hooks import hooks
    from core import delivery
    home=profile/"library-app"
    (home/"dreams").mkdir(parents=True)
    path=home/"dreams/SYNTHESIS.md"
    path.write_text("# SYNTHESIS\n## 索引\n- **样本** — 松石隐私\n## 一、记录\n### 样本\n松石隐私\n")
    Library.create(home,["codex"])
    assert not hooks.capture("s",[("a","b")],home)
    assert not (home/"dreaming/raw/s.jsonl").exists()
    assert not delivery.assemble_delivery(home,"s",{})
    assert not delivery.SynthesisDelivery(home).prefetch("样本",session_id="other",config={})
    assert not hooks.session_start({"session_id":"s"},home)


def test_malformed_or_foreign_manifest_is_refused_before_config_write(profile,capsys):
    home=profile/"library-app"
    assert not run(capsys,home,"setup","codex")[0]
    info=linker.load_manifest(home)
    others=profile/"unrelated.toml"
    others.write_text("value = 1\n")
    info["agents"]["codex"]["files"][0]["path"]=str(others)
    linker.save_manifest(home,info)
    assert run(capsys,home,"setup","codex")[0]
    assert others.read_text()=="value = 1\n"


def test_conflicting_capture_in_previous_install_requires_review(profile,capsys):
    home=profile/"book"
    path=profile/".codex/config.toml"
    before='[[hooks.Stop]]\n[[hooks.Stop.hooks]]\ntype="command"\ncommand="dreamory-hooks capture"\n'
    path.write_text(before)
    assert run(capsys,home,"setup","codex")[0]
    assert path.read_text()==before and not (profile/".codex/hooks.json").exists()


def test_unsupported_records_must_not_silently_pass_partial_sync(profile,capsys):
    home=profile/"book"
    f=write(profile/"tmp/records.jsonl",[dict(role="user",content="纸雕"),dict(type="mystery",data="huh")])
    assert not run(capsys,home,"setup","book","--log",f"book={f}")[0]
    code, report=run(capsys,home,"sync")
    assert code and report["gaps"]["book"]["unsupported"]==1
    assert run(capsys, home,"doctor","--hosts")[1]["hosts"]["book"]["history"]=="gaps"


@pytest.mark.parametrize("host", ["claude", "codex", "antigravity", "hermes"])
def test_manifest_entries_cannot_install_another_command(profile, capsys, host):
    home = profile / "notes"
    assert not run(capsys, home, "setup", host)[0]
    info = linker.load_manifest(home)
    config = info["agents"][host]["files"][0]
    path = Path(config["path"])
    if "block" in config:
        config["block"] = config["block"].replace("adapters", "unrelated")
    else:
        config["fields"][0]["value"]["command"] = "unrelated"
    linker.save_manifest(home, info)
    path.write_text("" if "block" in config else "{}")
    original = path.read_bytes()
    assert run(capsys, home, "setup", host)[0]
    assert path.read_bytes() == original


def test_current_schedule_and_recommendation_are_separate(profile, capsys):
    home = profile / "notes"
    assert not run(capsys, home, "setup", "codex", "--dream-at", "03:12")[0]
    code, discovery = run(capsys, home, "discover")
    assert not code and not discovery["schedule"]["enabled"]
    assert discovery["active_plan"]["dream"] == "03:12"


@pytest.mark.parametrize("settings", ['{"theme": "warm", "theme": "cool"}',
                                     '{"hooks": {"Stop": []}, "hooks": {}}'])
def test_ambiguous_json_is_not_silently_rewritten(profile, capsys, settings):
    home = profile / "notes"
    path = profile / ".claude/settings.json"
    path.write_text(settings)
    assert run(capsys, home, "setup", "claude")[0]
    assert path.read_text() == settings


def test_legacy_install_must_not_silently_become_managed(profile, capsys):
    home = profile / "old"
    linker.save_manifest(home, {"agents": {"codex": dict(agent="codex", mode="full", files=[])}})
    assert run(capsys, home, "setup", "codex")[0]
    assert not (home / "library").exists()
    assert not (home / "library.gate").exists()


def test_setup_fails_closed_on_ambient_legacy_home(profile, capsys, monkeypatch):
    hermes = profile / ".hermes"
    monkeypatch.setenv("HERMES_HOME", str(hermes))
    assert main(["setup", "codex"]) != 0
    capsys.readouterr()
    assert not (hermes / "library").exists()
    assert not (profile / ".codex/config.toml").exists()


def test_report_incomplete_hook_capture_and_clear_after_success(profile, capsys):
    from test_connected_memory import invoke
    home = profile / "notes"
    assert not run(capsys, home, "setup", "claude")[0]
    lib = Library(home)
    file = profile / ".claude/projects/example.jsonl"
    file.parent.mkdir()
    file.write_text('{"role":')
    def stop():
        invoke(lib, "claude", "Stop", session_id="example", transcript_path=str(file))
        return run(capsys, home, "doctor", "--hosts")[1]["hosts"]["claude"]
    assert stop()["capture_gaps"]["malformed"] == 1
    write(file, [dict(role="user", content="春水")])
    assert not stop().get("capture_gaps")
    assert lib.reader("claude").read("春水")
