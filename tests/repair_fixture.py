"""结构等价的台账夹具（演化批次一 · 项一，docs/TASK-evolution-batch1.md）。

九份台账（11-21 … 11-29）的**结构**照镜像正本仿形：条目号、状态词形、相邻日关系、
版式（早期版式表直接放在一级标题下 / 11-28 起「## 开项」节下）、列集（早期无「起始」列、
11-26 起多「复发」列）、台账表之后的干扰表（「已关」「判据」等没有状态列的表）。
标签 / 起始 / 定位 / 说明列一律中性占位，**正本内容不进仓库**。

本机有完整镜像时，``tests/test_dream_fixtures.py::test_real_mirror_matches_fixture``
会把正本与夹具逐份对结构（解析出的开项表、表头、状态词集合），证明夹具没走样。
"""

from __future__ import annotations

MIRROR_DATES = [f"2026-11-{day}" for day in range(21, 30)]

COLUMN_SETS = {
    "early": ("#", "标签", "原话定位", "状态", "说明"),
    "mid": ("#", "标签", "起始", "状态", "说明"),
    "late": ("#", "标签", "起始", "状态", "复发", "说明"),
}


def _open(n: int, **overrides) -> dict:
    """1…n 全是纯「开」，再用 ``overrides`` 改个别条目（键写 ``r1=`` 这种形式）。"""
    rows = {i: "开" for i in range(1, n + 1)}
    for key, value in overrides.items():
        rows[int(key[1:])] = value
    return rows


def _t(header: str, rows: int) -> tuple[list[str], int]:
    """一张干扰表：表头 + 行数（单元格全是占位）。"""
    return (header.split(" | "), rows)


# 每份台账：标题 / 列集 / 是否在「## 开项」节下 / 状态矩阵 / 复发列 / 表后小节（标题, 可选干扰表）。
# 状态值是 str 或 ``(状态词, 粗体外的括注)``——后者对应「**开 · 已复发**（11-24 升级）」。
SPEC: dict[str, dict] = {
    "2026-11-21": dict(
        title="修复线 · 截至 2026-11-21", columns="early", status=_open(5),
        after=[("## 观察", None)]),
    "2026-11-22": dict(
        title="修复线 · 截至 2026-11-22", columns="mid", status=_open(8),
        after=[("## 今日新增（原记录，保留）", None), ("## 观察", None), ("## 纪律不变", None)]),
    "2026-11-23": dict(
        title="修复线 · 截至 2026-11-23", columns="mid", status=_open(10),
        after=[("## 今日新增（原记录，保留）", None), ("## 今日注意（未构成摩擦）", None)]),
    "2026-11-24": dict(
        title="修复线 · 截至 2026-11-24", columns="mid",
        status=_open(14, r1="开 · 已复发", r2="开 · 已复发", r10="开 · 当日两次"),
        after=[("## 判据", None), ("## 观察", None)]),
    "2026-11-25": dict(
        title="修复线 · 截至 2026-11-25", columns="mid",
        status=_open(16, r1="开 · 已复发", r2="开 · 已复发",
                     r7=("开 · 已复发", "（11-24 升级）"), r10="开 · 累计三次", r12="开（最重）"),
        after=[("## 今日新增（原记录，保留）", None), ("## 今日注意（原记录，保留）", None),
               ("## 观察（全量重跑后重写）", None)]),
    "2026-11-26": dict(
        title="修复线 · 截至 2026-11-26", columns="late",
        status=_open(18, r2="开 · 模式（四次）", r7="开 · 已复发", r10="开 · 三次",
                     r12="开（最重）", r15="开（新）"),
        relapse={1: "11-24", 2: "11-24、11-25、11-26", 7: "11-24", 10: "11-24×2、11-25",
                 13: "11-26", 17: "11-26", 18: "11-26"},
        after=[("## 判据", _t("类 | 条 | 一句话修法", 4)), ("## 观察", None)]),
    "2026-11-27": dict(
        title="修复线 · 2026-11-27", columns="early",
        status=_open(8, r4="开（反复）"),
        after=[("## 已关", _t("# | 标签 | 怎么关的", 3)), ("## 观察（全量重跑后改写）", None)]),
    "2026-11-28": dict(
        title="修复线 · 截至 2026-11-28", columns="late", open_section="## 开项（累计 20 条）",
        status=_open(20, r1="开 · 五次", r2="开 · 模式（五次）", r4="开 · 三次", r7="开 · 已复发",
                     r10="开 · 五次", r12="开（最重）", r13="开 · 四次"),
        relapse={1: "11-24、11-27、**11-28**", 2: "11-24、11-25、11-26、**11-28**",
                 4: "11-27、**11-28**", 7: "11-24", 10: "11-24×2、11-25、11-27",
                 13: "11-26、11-27、**11-28**", 17: "11-26", 18: "11-26"},
        after=[("## 已关", _t("# | 标签 | 怎么关的", 4)), ("## 判据", _t("类 | 条 | 一句话修法", 4)),
               ("## 观察", None)]),
    "2026-11-29": dict(
        title="修复线 · 截至 2026-11-29", columns="late", open_section="## 开项（累计 20 条）",
        status=_open(20, r1="开 · 五次", r2="开 · 模式（五次）", r4="开 · 四次", r7="开 · 已复发",
                     r10="开 · 七次（口径已核正）", r12="开（最重）", r13="开 · 四次",
                     r16="开 · 二次", r17="开 · 三次"),
        relapse={1: "11-24、11-27、11-28", 2: "11-24、11-25、11-26、11-28",
                 4: "11-27、11-28、**11-29**", 7: "11-24", 10: "**11-24×2、11-25×1、11-27×4**",
                 13: "11-26、11-27、11-28", 16: "**11-29**", 17: "11-26、**11-29**", 18: "11-26"},
        after=[("## 第 10 条专项核对（2026-11-29，按示例第 6 条要求）", _t("行 | 我说的原话 | 实际时间", 4)),
               ("## 配置变化（2026-11-29 保鲜检查）", _t("口径 | 计算 | 结果", 3)),
               ("## 毕业提名（2026-11-29 检查）", _t("条 | 复发次数 | 形状", 3)),
               ("## 观察", None)]),
}
# 九份台账的开项条数（按日期顺序）——只记条数，不记内容。
MIRROR_ROW_COUNTS = [len(SPEC[d]["status"]) for d in MIRROR_DATES]


def _start(date: str, rid: int) -> str:
    """「起始」列 = 该条目号首次出现那天的 ``MM-DD``。"""
    for d in MIRROR_DATES:
        if rid in SPEC[d]["status"]:
            return d[5:]
    return date[5:]


def _status_cell(value) -> str:
    if isinstance(value, tuple):
        return f"**{value[0]}**{value[1]}"
    return f"**{value}**"


def _table(header: list[str], rows: int) -> list[str]:
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    for i in range(1, rows + 1):
        out.append("| " + " | ".join(f"占位{i}-{j}" for j in range(len(header))) + " |")
    return out


def ledger_text(date: str) -> str:
    """渲染某一天的结构等价台账（Markdown）。"""
    spec = SPEC[date]
    cols = COLUMN_SETS[spec["columns"]]
    lines = [f"# {spec['title']}", ""]
    if spec.get("open_section"):
        lines += [spec["open_section"], ""]
    lines.append("| " + " | ".join(cols) + " |")
    lines.append("|" + "---|" * len(cols))
    for rid in sorted(spec["status"]):
        cells = {
            "#": str(rid), "标签": f"标签{rid}", "起始": _start(date, rid),
            "原话定位": f"定位{rid}", "状态": _status_cell(spec["status"][rid]),
            "复发": spec.get("relapse", {}).get(rid, "—"), "说明": f"说明{rid}。",
        }
        lines.append("| " + " | ".join(cells[c] for c in cols) + " |")
    for heading, table in spec["after"]:
        lines += ["", heading, ""]
        if table:
            lines += _table(*table)
    return "\n".join(lines) + "\n"


def write_mirror(tmp_path, dates=None):
    """把九份（或指定几份）夹具台账写到 ``tmp_path/repair/<date>.md``，返回该目录。"""
    repair_dir = tmp_path / "repair"
    repair_dir.mkdir(parents=True, exist_ok=True)
    for d in dates or MIRROR_DATES:
        (repair_dir / f"{d}.md").write_text(ledger_text(d), encoding="utf-8")
    return repair_dir
