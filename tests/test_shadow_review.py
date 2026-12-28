"""Local-only, version-bound queue tests. No host state or credentials."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from adapters import shadow_review as queue
from adapters.cli import main
from core import shadow


def generate(tmp_path, notes):
    sources = {}
    for name, text in notes.items():
        p = tmp_path / name / "dreams/SYNTHESIS.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("## 分类\n" + text, encoding="utf-8")
        sources[name] = p.parent.parent
    out = tmp_path / "out"
    return out / shadow.build(sources, out)["generation"]


@pytest.mark.parametrize("field", ["origin", "parts", "scope", "sources"])
def test_resealed_out_of_scope_reference_is_rejected(tmp_path, field):
    d = generate(tmp_path, {"one": "### A\ntext\n"})
    manifest = d / "manifest.json"
    doc = json.loads(manifest.read_bytes())
    row = next(iter(doc["entries"].values()))
    if field == "sources":
        doc["sources"]["one"]["../other"] = "0" * 64
    else:
        row[field] = ["../other"] if field == "parts" else "../other"
    manifest.write_bytes(shadow._json(doc))
    new = d.rename(d.parent / shadow._hash(shadow._json(shadow._tree(d))))
    with pytest.raises(ValueError):
        shadow.verify(new)


def test_redaction_and_noninteractive_default(tmp_path, capsys, monkeypatch):
    d = generate(tmp_path, {"one": "### PRIVATE_TITLE\nPRIVATE_DETAIL\n"})
    assert main(["shadow-review", str(d)]) == 0
    display = capsys.readouterr().out
    assert "PRIVATE" not in display
    row = json.loads(display)["items"][0]
    assert row["scope"] == "pending" and row["trace"] == "unverified"
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert main(["shadow-review", str(d), "--interactive"]) == 1
    assert "PRIVATE" not in capsys.readouterr().out
    assert not shadow.probe(d, "one", "PRIVATE_DETAIL")


def test_route_hold_and_no_source_write(tmp_path):
    d = generate(tmp_path, {"one": "### travel\nharbour train\n"})
    row = queue.inventory(d)[0]
    action = {row["id"]: (row["revision"], "topics/travel")}
    d2 = queue.revise(d, action)
    assert d2 != d
    assert shadow.probe(d2, "one", "harbour", topics=["travel"])
    assert not shadow.probe(d, "one", "harbour", topics=["travel"])
    assert not shadow.probe(d2, "one", "harbour")
    d3 = queue.revise(d2, {row["id"]: (row["revision"], "pending")})
    assert not shadow.probe(d3, "one", "harbour", topics=["travel"])
    assert (tmp_path / "one/dreams/SYNTHESIS.md").read_text(encoding="utf-8").endswith("harbour train\n")
    with pytest.raises(ValueError):
        queue.revise(d, {row["id"]: ("old", "core")})
    with pytest.raises(ValueError):
        queue.revise(d, {row["id"]: (row["revision"], "topics/../private")})


def test_conflict_requires_single_choice_and_keeps_loser_hidden(tmp_path):
    d = generate(tmp_path, {"one": "### package\nrelease blue", "two": "### package\nrelease green"})
    items = queue.inventory(d)
    assert len(items) == 2 and all(r["scope"] == "conflict" for r in items)
    assert len({r["conflict"] for r in items}) == 1
    with pytest.raises(ValueError):
        queue.revise(d, {r["id"]: (r["revision"], "core") for r in items})
    a = next(r for r in items if r["origin"] == "one")
    d2 = queue.revise(d, {a["id"]: (a["revision"], "core")})
    assert {i["text"] for i in shadow.probe(d2, "one", "release")} == {"release blue"}
    suppressed = next(r for r in queue.inventory(d2) if r["origin"] == "two")
    assert suppressed["scope"] == "superseded"
    p = tmp_path / "one/dreams/SYNTHESIS.md"
    p.write_text("## notes\n### different\nrelease red\n", encoding="utf-8")
    result = shadow.build({"one": tmp_path / "one", "two": tmp_path / "two"}, tmp_path / "out",
                          previous=d2, routes={suppressed["id"]: (suppressed["revision"], "core")})
    assert not shadow.probe(d2.parent / result["generation"], "one", "release")


def test_candidate_conflict_across_different_titles(tmp_path):
    d = generate(tmp_path, {"a": "### meal\n用户喜欢抹茶。", "b": "### drink\n用户不喜欢抹茶。"})
    items = queue.inventory(d)
    assert all(row["scope"] == "conflict" for row in items)
    assert not shadow.probe(d, "one", "抹茶")


def test_untrusted_quote_and_proposal_cannot_replace_decision(tmp_path):
    d = generate(tmp_path, {"a": "### phase\n用户已决定维持原状。", "b": "### phase\n建议换方案。"})
    row = next(r for r in queue.inventory(d) if r["origin"] == "b")
    with pytest.raises(ValueError):
        queue.revise(d, {row["id"]: (row["revision"], "core")})


def test_concurrent_review_deterministic(tmp_path):
    d = generate(tmp_path, {"a": "### note\nshared alpha"})
    row = queue.inventory(d)[0]
    def apply(_):
        return queue.revise(d, {row["id"]: (row["revision"], "agents/one")})
    with ThreadPoolExecutor(3) as pool:
        assert len(set(pool.map(apply, range(3)))) == 1
