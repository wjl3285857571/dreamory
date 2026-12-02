"""阶段 C Hermes 适配回归：双链路无行为变化等价测试（7 项冒烟场景）。

对应任务书第 3 节「无行为变化证据（双链路冒烟对照）」。两条链路：

- 链路 A（``plugin/`` 垫片链路）：下游消费方经 ``plugin.*`` 命名空间访问——即
  ``plugin.X is core.X`` 的 re-export 垫片（cron 脚本 ``python -m plugin.dream``、
  ``from plugin.config import ...`` 等非宿主消费方）。
- 链路 B（``adapters/native/`` 协议链路）：Hermes 宿主经 ``DreamingMemoryProvider``
  的协议方法访问（``initialize`` / ``sync_turn`` / ``prefetch`` / ``handle_tool_call`` /
  ``on_session_end`` / ``on_session_switch`` 等）；协议之外的面（config 写、dream_prep
  这类 cron/CLI 面）本适配层不暴露，由 ``core.*`` 直接提供。

每条场景都在两个隔离 HOME（tmp_path）下跑同一输入，比对**规范化输出**（剥掉时间戳等
非确定性字段）一致，证明抽取后适配层行为与直接经 core 一致、无核心逻辑复制。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# 链路 A 的入口：plugin.* 垫片（== core.*）。
from plugin import DreamingMemoryProvider  # noqa: E402  (re-export from adapters.native)
from plugin import config as pc  # noqa: E402
from plugin import delivery as pd  # noqa: E402
from plugin import dream as pdream  # noqa: E402
from plugin import journal as pj  # noqa: E402
from plugin import search as psearch  # noqa: E402
from plugin import storage as ps  # noqa: E402
from plugin import strength as pstrength  # noqa: E402

# ---------------------------------------------------------------------------
# 规范化工具：把时间戳等非确定性内容抹成占位符
# ---------------------------------------------------------------------------

_TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}[T ][0-9:.]+(?:\+[0-9:]+)?")


def _canon_text(s: object) -> str:
    return _TS_RE.sub("<TS>", str(s))


def _raw_snapshot(home: Path) -> dict:
    """raw/*.jsonl 结构快照（去掉 ts 字段）。"""
    raw_dir = home / "dreaming" / "raw"
    out: dict = {}
    for p in sorted(raw_dir.glob("*.jsonl")):
        lines = []
        for line in p.read_text(encoding="utf-8").splitlines():
            obj = json.loads(line)
            obj.pop("ts", None)
            lines.append(obj)
        out[p.name] = lines
    return out


def _journal_snapshot(home: Path) -> list:
    """journal.jsonl 结构快照（去掉 ts）。"""
    p = home / "dreaming" / "journal.jsonl"
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        obj = json.loads(line)
        obj.pop("ts", None)
        out.append(obj)
    return out


def _strength_snapshot(home: Path) -> dict:
    """strength.json 规范化快照：synth {name: use_count}、journal [(type, use_count)]。

    journal 键是内容哈希（含 ts，两次运行不同），故按 (type, use_count) 归一；
    synth 键是 ### 标题名，天然确定。
    """
    p = home / "dreams" / "strength.json"
    if not p.exists():
        return {"synth": {}, "journal": []}
    data = json.loads(p.read_text(encoding="utf-8"))
    synth = {k: v.get("use_count") for k, v in sorted(data.get("synth", {}).items())}
    journal = sorted((v.get("type"), v.get("use_count"))
                     for v in data.get("journal", {}).values())
    return {"synth": synth, "journal": journal}


def _prefetch_state(home: Path) -> dict:
    """prefetch_state.json 每个会话的 (date, hash)（去掉 sent_at 时间戳）。"""
    p = home / "dreaming" / "prefetch_state.json"
    if not p.exists():
        return {}
    data = json.loads(p.read_text(encoding="utf-8"))
    return {k: {"date": v.get("date"), "hash": v.get("hash")}
            for k, v in data.items()}


def _write_synthesis(home: Path, text: str) -> None:
    d = home / "dreams"
    d.mkdir(parents=True, exist_ok=True)
    (d / "SYNTHESIS.md").write_text(text, encoding="utf-8")


def _seed_search_data(home: Path) -> None:
    """给 search 场景种入相同的一份 raw + journal 原文（含固定 ts）。"""
    raw_dir = home / "dreaming" / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    (raw_dir / "sess-alpha.jsonl").write_text(
        json.dumps({"v": 1, "type": "turn", "ts": "2026-12-01T10:00:00+08:00",
                    "session_id": "sess-alpha", "file": "sess-alpha", "turn": 1,
                    "user": "登录问题解决了", "assistant": "好的"},
                   ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    jp = home / "dreaming" / "journal.jsonl"
    jp.write_text(
        json.dumps({"v": 1, "ts": "2026-12-01T11:00:00+08:00",
                    "session_id": "sess-beta", "type": "fact",
                    "text": "把登录问题解决了"}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def _seed_raw_day(home: Path, date: str) -> None:
    """给 dream_prep 场景种入一整天（含同天 session_end）的 raw。"""
    raw_dir = home / "dreaming" / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    ts = f"{date}T10:00:00+08:00"
    (raw_dir / "sess-x.jsonl").write_text(
        json.dumps({"v": 1, "type": "turn", "ts": ts, "session_id": "sess-x",
                    "file": "sess-x", "turn": 1,
                    "user": "你好", "assistant": "你好呀"}, ensure_ascii=False) + "\n"
        + json.dumps({"v": 1, "type": "session_end", "ts": ts,
                      "session_id": "sess-x", "file": "sess-x", "turns": 1},
                     ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


SYNTH = "## 节\n### 条目A\n正文A\n### 条目B\n正文B\n"


# ---------------------------------------------------------------------------
# 场景 1：config 读写
# ---------------------------------------------------------------------------

def test_scenario1_config(tmp_path: Path) -> None:
    homeA = tmp_path / "A"
    homeB = tmp_path / "B"
    custom = {"language": "en", "prefetch_strategy": "every_turn"}

    # 链路 A：plugin.config（== core.config）写 + 读
    pc.write_config(custom, homeA)
    cfgA, errA = pc.load_config(homeA)
    assert errA == ""
    assert cfgA["language"] == "en"
    assert cfgA["prefetch_strategy"] == "every_turn"

    # 链路 B：适配层 initialize 经 core.config 读同一份文件（同 HOME 直接比对，
    # 因 workspace 键内嵌 HOME 路径，跨 HOME 比对无意义）
    pc.write_config(custom, homeB)
    prov = DreamingMemoryProvider()
    prov.initialize("sess-1", hermes_home=str(homeB))
    assert prov._config == pc.load_config(homeB)[0]

    # 垫片同一实现：plugin.config is core.config
    import core.config as core_config
    assert pc is core_config


# ---------------------------------------------------------------------------
# 场景 2：raw 落盘（sync_turn / on_session_end / on_session_switch）
# ---------------------------------------------------------------------------

def test_scenario2_raw(tmp_path: Path) -> None:
    homeA = tmp_path / "A"
    homeB = tmp_path / "B"
    sid1, sid2 = "sess-alpha", "sess-beta"

    # 链路 A：plugin.storage.RawStorage 直接
    st = ps.RawStorage(homeA)
    st.record_turn(sid1, "你好", "你好呀")
    st.record_session_end(sid1)
    st.on_switch(sid2, reset=True)
    st.record_turn(sid2, "再来一轮", "收到")

    # 链路 B：适配层协议（on_session_end 额外写 journal session_end，属场景 4 关注）
    prov = DreamingMemoryProvider()
    prov.initialize(sid1, hermes_home=str(homeB))
    prov.sync_turn("你好", "你好呀")
    prov.on_session_end([])
    prov.on_session_switch(sid2, reset=True)
    prov.sync_turn("再来一轮", "收到")

    assert _raw_snapshot(homeA) == _raw_snapshot(homeB)


# ---------------------------------------------------------------------------
# 场景 3：prefetch 递送（on_change + queue_prefetch）
# ---------------------------------------------------------------------------

def test_scenario3_prefetch(tmp_path: Path) -> None:
    homeA = tmp_path / "A"
    homeB = tmp_path / "B"
    sid = "sess-1"
    _write_synthesis(homeA, SYNTH)
    _write_synthesis(homeB, SYNTH)
    cfgA, _ = pc.load_config(homeA)

    # 链路 A：plugin.delivery.SynthesisDelivery 直接
    d = pd.SynthesisDelivery(homeA)
    d.queue_prefetch("q", session_id=sid, config=cfgA)
    r1a = d.prefetch("q", session_id=sid, config=cfgA)
    r2a = d.prefetch("q", session_id=sid, config=cfgA)

    # 链路 B：适配层 queue_prefetch + prefetch（prefetch 额外记 SYNTHESIS 强度账，
    # 属场景 6 关注，此处只比递送文本与 prefetch_state）
    prov = DreamingMemoryProvider()
    prov.initialize(sid, hermes_home=str(homeB))
    prov.queue_prefetch("q", session_id=sid)
    r1b = prov.prefetch("q", session_id=sid)
    r2b = prov.prefetch("q", session_id=sid)

    assert r1a == r1b
    assert r2a == r2b == ""  # on_change 第二次应为空
    assert _prefetch_state(homeA) == _prefetch_state(homeB)


# ---------------------------------------------------------------------------
# 场景 4：journal 记事（dreaming_record + prefetch 递送）
# ---------------------------------------------------------------------------

def test_scenario4_journal(tmp_path: Path) -> None:
    homeA = tmp_path / "A"
    homeB = tmp_path / "B"
    writer, reader = "sess-writer", "sess-reader"
    fact = {"type": "fact", "text": "把登录问题解决了"}
    cfgA, _ = pc.load_config(homeA)

    # 链路 A：plugin.journal 直接
    j = pj.Journal(homeA)
    retA = j.handle_tool_call("dreaming_record", fact, session_id=writer)
    delivA = j.deliver(reader, cfgA)

    # 链路 B：适配层 handle_tool_call + prefetch（journal 递送）
    w = DreamingMemoryProvider()
    w.initialize(writer, hermes_home=str(homeB))
    r = DreamingMemoryProvider()
    r.initialize(reader, hermes_home=str(homeB))
    retB = w.handle_tool_call("dreaming_record", fact)
    delivB = r.prefetch("q", session_id=reader)

    assert _canon_text(retA) == _canon_text(retB)  # recorded 时间戳归一
    assert _canon_text(delivA) == _canon_text(delivB)  # 递送行内时间戳归一
    assert _journal_snapshot(homeA) == _journal_snapshot(homeB)


# ---------------------------------------------------------------------------
# 场景 5：原文检索（dreaming_search 命中与未命中）
# ---------------------------------------------------------------------------

def test_scenario5_search(tmp_path: Path) -> None:
    homeA = tmp_path / "A"
    homeB = tmp_path / "B"
    _seed_search_data(homeA)
    _seed_search_data(homeB)

    # 链路 A：plugin.search.RawSearch 直接
    s = psearch.RawSearch(homeA)
    hitA = s.handle_tool_call("dreaming_search", {"query": "登录"})
    missA = s.handle_tool_call("dreaming_search", {"query": "不存在的词xyz"})

    # 链路 B：适配层 handle_tool_call（额外记 journal 命中强度账，属场景 6 关注）
    prov = DreamingMemoryProvider()
    prov.initialize("sess", hermes_home=str(homeB))
    hitB = prov.handle_tool_call("dreaming_search", {"query": "登录"})
    missB = prov.handle_tool_call("dreaming_search", {"query": "不存在的词xyz"})

    # 检索结果不含活时间戳（ts 来自种入的原文），可直接比
    assert json.loads(hitA) == json.loads(hitB)
    assert json.loads(missA) == json.loads(missB)


# ---------------------------------------------------------------------------
# 场景 6：强度记账（strength.json 旁路更新）
# ---------------------------------------------------------------------------

def test_scenario6_strength(tmp_path: Path) -> None:
    homeA = tmp_path / "A"
    homeB = tmp_path / "B"
    writer, reader = "sess-writer", "sess-reader"
    text = "把登录问题解决了"
    _write_synthesis(homeA, SYNTH)
    _write_synthesis(homeB, SYNTH)
    cfgA, _ = pc.load_config(homeA)

    # 链路 A：plugin.strength / journal / search 直接（复刻适配层三处记账调用）
    ledger = pstrength.StrengthLedger(homeA)
    ledger.record_synth_delivery()  # ① SYNTHESIS 整份递送
    j = pj.Journal(homeA)
    j.append(writer, "fact", text)
    j.deliver(reader, cfgA)  # ② journal 递送（内部记被用）
    hits = psearch.RawSearch(homeA).run({"query": "登录"})["results"]
    ledger.record_search_hits(  # ③ 原文检索命中（journal/peer 条目）
        [h for h in hits if h.get("kind") in ("journal", "journal_peer")])

    # 链路 B：适配层协议（prefetch 触发 ① ②、handle_tool_call 触发 ③）
    w = DreamingMemoryProvider()
    w.initialize(writer, hermes_home=str(homeB))
    r = DreamingMemoryProvider()
    r.initialize(reader, hermes_home=str(homeB))
    r.prefetch("q", session_id=reader)  # ① SYNTHESIS 递送（此时无 journal）
    w.handle_tool_call("dreaming_record", {"type": "fact", "text": text})
    r.prefetch("q", session_id=reader)  # ② journal 递送（记被用）
    r.handle_tool_call("dreaming_search", {"query": "登录"})  # ③ 检索命中

    assert _strength_snapshot(homeA) == _strength_snapshot(homeB)


# ---------------------------------------------------------------------------
# 场景 7：dream_prep（备料包与分级输出）
# ---------------------------------------------------------------------------

def test_scenario7_dream_prep(tmp_path: Path) -> None:
    homeA = tmp_path / "A"
    homeB = tmp_path / "B"
    date = "2026-12-01"
    _seed_raw_day(homeA, date)
    _seed_raw_day(homeB, date)

    # dream_prep 是 cron/CLI 面，不在 MemoryProvider 协议里；其「适配层」就是
    # plugin.dream -> core.dream 的 sys.modules 别名（同一实现）。
    import core.dream as core_dream
    assert pdream is core_dream
    assert pdream.dream_prep is core_dream.dream_prep

    # 垫片链路 vs core 直接，同一输入，确定性字段一致（强度表/提名含 now 派生值，不比）
    resA = pdream.dream_prep(date, home=homeA)
    resB = core_dream.dream_prep(date, home=homeB)
    det = ["ok", "date", "sessions", "turns_raw", "turns_kept",
           "duplicates_removed", "chars_raw", "chars_kept",
           "excluded_dream_sessions", "session_end_backfilled",
           "level", "level_reason", "lean_streak"]
    assert {k: resA[k] for k in det} == {k: resB[k] for k in det}
