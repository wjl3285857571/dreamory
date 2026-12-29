"""统一记忆的可丢弃目录。这里只存定位、筛选条件和分词，权威记录在库外层。"""
from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict

from . import organize, shadow, triage
from .search import tokenize_text

SCHEMA = """
CREATE TABLE memory (
    id TEXT UNIQUE NOT NULL, identity TEXT UNIQUE NOT NULL, original TEXT NOT NULL,
    digest TEXT NOT NULL, revision INTEGER NOT NULL, owner TEXT NOT NULL,
    agent TEXT NOT NULL, speaker TEXT NOT NULL, kind TEXT NOT NULL,
    stamp TEXT, day TEXT, moment TEXT, position INTEGER, stream TEXT,
    subject TEXT, state TEXT, context TEXT, project TEXT, private INTEGER,
    historical INTEGER, until_day TEXT, withdrawn INTEGER DEFAULT 0, current INTEGER DEFAULT 1
);
CREATE INDEX timeline ON memory(day,moment,agent,stream,position);
CREATE INDEX versions ON memory(subject,moment);
CREATE INDEX kind ON memory(kind,current);
CREATE TABLE access(id TEXT, host TEXT, PRIMARY KEY(host,id)) WITHOUT ROWID;
CREATE TABLE related(child TEXT, parent TEXT, PRIMARY KEY(child,parent)) WITHOUT ROWID;
CREATE VIRTUAL TABLE terms USING fts5(tokens, content='', detail=none, tokenize="unicode61 tokenchars '_./:-'" );
"""
KINDS = ("raw", "daily", "decision", "fact", "fix", "summary", "practice")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_COMPLETION = re.compile(r"已完成|通过测试|测试通过|待测试|修复|待验收|待发布")
_PROJECT = re.compile(r"(?:[\w-]{2,32}\s*项目|项目[：:「《]|开发|部署|版本|代码|验收|测试|发布|接口)", re.I)
_SPOKEN = re.compile(r"^(?:请|帮我|查询|查一下|关于|想知道|告诉我|我当时|我说过|我们|现在|目前|最近|昨天|今天|之前|以前|过去|原话|当时|最新的?)+")
_HISTORY = re.compile(r"当时|过去|原定|以前|旧版|历史|之前|曾经|\bhistory\b", re.I)
_QUOTE = re.compile(r"原话|原文|怎么说|谁说|逐字|原句|\bverbatim\b", re.I)
_ALIASES = (("发布", "上线", "发版"), ("撤销", "取消"), ("截止", "期限"),
            ("导出", "输出"), ("核对", "复核"), ("回退", "回滚"), ("未完成", "待办", "没做完"))


def timestamp(value):
    """日期按原消息所在时区归档，排序用 UTC。只有日期时绝不补时分。"""
    if not value or not isinstance(value, str):
        return "", ""
    try:
        if _DATE.fullmatch(value):
            return dt.date.fromisoformat(value).isoformat(), value
        if not re.match(r"^\d{4}-\d\d-\d\d[T ]\d\d:\d\d", value):
            return "", ""
        time = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        day = time.date().isoformat()
        if time.tzinfo:
            time = time.astimezone(dt.timezone.utc)
        return day, time.isoformat()
    except (ValueError, OverflowError):
        return "", ""


def _terms(text):
    return " ".join(dict.fromkeys(tokenize_text(text)))


def _key(value):
    return shadow._hash(shadow._json(value))


def attributes(record):
    text, kind = record["text"], record["kind"]
    label = record.get("title", "")
    context = triage.context_only(label, text) or ""
    task = organize.task_event(text) if record["speaker"] != "assistant" else None
    project = record.get("project", "")
    if not project:
        match = organize._NAMES.search(text)
        if match:
            project = next(filter(None, match.groups())).strip()
    state, subject = "", record.get("subject", "")
    if task:
        state, name = task
        subject = "task/" + name
    elif not subject and kind in ("decision", "fact", "raw"):
        # 仅认有明确对象的改口。项目名本身不等于主题，同一项目可有许多决定。
        match = re.fullmatch(r"([^，。！？\n]{2,48}?)(?:已经|最后|现在|最终)?(?:决定采用|决定用|改用|改为|定为|确定为|选用)([^，。！？\n]+)[。]?", text)
        if match and record["speaker"] != "assistant":
            subject = "choice/" + match[1].strip()
    if context:
        subject, state = "", ""
    if subject:
        subject = _key([record["owner"], project.casefold(), subject.casefold()])
    return dict(subject=subject, state=state, context=context, project=project.casefold(),
                private=bool(record.get("private") or organize.restricted(label + "\n" + text)))


def index_record(db, record, digest, revision, *, old=None):
    """按一枚稳定 ID 建目录。订正覆盖检索词，原记录保留供所有者核对。"""
    uid = record["id"]
    day, moment = timestamp(record.get("event_at") or record["ts"])
    meta = attributes(record)
    if old is not None:
        pos = db.execute("SELECT rowid FROM memory WHERE id=?", (uid,)).fetchone()[0]
        db.execute("INSERT INTO terms(terms,rowid,tokens) VALUES('delete',?,?)",
                   (pos, _terms(old.get("title", "") + "\n" + old["text"])))
        db.execute("DELETE FROM memory WHERE id=?", (uid,))
        db.execute("DELETE FROM access WHERE id=?", (uid,))
    cursor = db.execute("""INSERT INTO memory
        (id,identity,original,digest,revision,owner,agent,speaker,kind,stamp,day,moment,position,
         stream,subject,state,context,project,private,historical,until_day)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (uid, record["identity"], record["original"], digest, revision, record["owner"],
         record["agent"], record["speaker"], record["kind"], record["ts"], day, moment,
         record["order"], _key([record["agent"], record["session"]]), meta["subject"],
         meta["state"], meta["context"], meta["project"], meta["private"],
         bool(record.get("historical")), record.get("until", "")))
    db.execute("INSERT INTO terms(rowid,tokens) VALUES(?,?)",
               (cursor.lastrowid, _terms(record.get("title", "") + "\n" + record["text"])))
    if record["owner"]:
        db.execute("INSERT INTO access VALUES(?,?)", (uid, record["owner"]))
    db.executemany("INSERT OR IGNORE INTO related VALUES(?,?)",
                   [(uid, parent) for parent in record.get("depends", [])])
    return meta["subject"], day


def update_subjects(db, subjects):
    for key in set(subjects) - {""}:
        # 晚到的记录只能回到原来位置。撤回最新决定也不能让已失效的旧决定复活。
        db.execute("""UPDATE memory SET current=(id=(SELECT id FROM memory WHERE subject=?
                      ORDER BY moment DESC, state IN ('done','cancelled') DESC, agent DESC,
                               stream DESC, position DESC, identity DESC LIMIT 1))
                      WHERE subject=?""", (key, key))


def section(row, text):
    if row["context"] == "quote":
        return "摘录与转述"
    if row["state"]:
        return "计划与进展"
    if row["project"] or _PROJECT.search(text) or _COMPLETION.search(text):
        return "项目开发"
    return {"decision": "决定", "practice": "方法与经验", "fix": "方法与经验",
            "summary": "已有总结"}.get(row["kind"], "生活动态")


def _line(row, text):
    speaker = {"user": "用户", "assistant": "助手", "note": "记事", "summary": "总结"}.get(
        row["speaker"], row["speaker"])
    clock = row["stamp"][11:16] if row["stamp"][:10] == row["day"] else ""
    prefix = " · ".join(filter(None, [clock, row["agent"], speaker]))
    # Markdown 仅供所有者回顾，正文始终是数据，不能插入外部图片或伪造标题。
    body = " ".join(text.split()).replace("<", "&lt;").replace("[", r"\[")
    return f"- {prefix} · {body[:200]}{'…' if len(body) > 200 else ''}"


def daily(db, day, fetch):
    groups = defaultdict(list)
    for row in db.execute("""SELECT * FROM memory WHERE day=? AND withdrawn=0
                              ORDER BY moment,agent,stream,position,speaker DESC,identity""", (day,)):
        text = fetch(row)["text"]
        groups[section(row, text)].append(_line(row, text))
    if not groups:
        return ""
    return "# " + day + "\n\n" + "\n\n".join(
        "## " + h + "\n" + "\n".join(rows) for h, rows in sorted(groups.items())) + "\n"


def long_term(db, fetch):
    out = ["# LongTerm"]
    prev = None
    for row in db.execute("""SELECT * FROM memory WHERE current AND NOT withdrawn AND context=''
        AND owner<>'' AND (kind IN ('decision','fact','summary') OR (subject<>'' AND state=''))
        AND (until_day='' OR until_day>=?) AND (day='' OR day<=?) AND state=''
        ORDER BY owner, moment DESC, identity""", (dt.date.today().isoformat(),) * 2):
        if prev != row["owner"]:
            prev = row["owner"]
            out.append("\n## " + prev)
        out.append(_line(row, fetch(row)["text"]))
    return "\n".join(out) + "\n"


def _focus(query):
    text = _SPOKEN.sub("", query.strip())
    text = re.sub(r"(?:怎么说的?|是什么|怎么样|是啥|是哪个|说了什么|有哪些|怎么定的|什么|谁说的?|[的呢吗呀？?。！!])+$", "", text).strip()
    return text or query.strip()


def _variants(query):
    yield query
    for group in _ALIASES:
        for word in group:
            if word in query:
                for synonym in group:
                    if synonym != word:
                        yield query.replace(word, synonym)


def _candidates(db, host, words, source, agent, since, until, project, history, opening, today):
    # 搜索语法只由分词器生成，所有运行时值绑定；不在未获准集合上做 BM25。
    clauses = ["a.host=?", "NOT m.withdrawn", "(m.until_day='' OR m.until_day>=?)"]
    args = [host, today]
    if not history:
        clauses.extend(["m.current", "(m.day='' OR m.day<=?)"])
        args.append(today)
    if source in ("raw", "turns"):
        clauses.append("m.kind='raw'")
    elif source in ("synthesis", "longterm"):
        clauses.append("(m.kind IN ('summary','decision','fact') OR (m.subject<>'' AND m.state=''))")
    elif source in ("journal", "inbox"):
        clauses.append("m.kind IN ('daily','decision','fact','fix')")
    elif source == "practices":
        clauses.append("m.kind IN ('practice','fix')")
    elif source not in ("recent", "daily", "all", None):
        return ()
    for key, test, value in [("agent", "=", agent), ("project", "=", project),
                             ("day", ">=", since), ("day", "<=", until)]:
        if value:
            clauses.append("m." + key + test + "?")
            args.append(value)
    if until:
        clauses.append("m.day<>''")
    if words:
        clauses.append("m.rowid IN (SELECT rowid FROM terms WHERE terms MATCH ?)")
        args.append(" OR ".join('"' + w.replace('"', '""') + '"' for w in sorted(words)))
    if opening:
        clauses.append("m.context='' AND NOT m.private AND m.state NOT IN ('done','cancelled') "
                       "AND (m.state='open' OR m.kind IN ('decision','daily','fact','fix') OR m.subject<>'')")
    if not words and not opening and not (since or until or source in ("daily", "recent", "practices")):
        return ()
    sql = """SELECT m.* FROM memory m JOIN access a ON a.id=m.id WHERE """ + " AND ".join(clauses)
    return db.execute(sql + " ORDER BY m.moment DESC,m.agent,m.stream,m.position DESC,m.identity", args)


def allowed(db, uid, host, today):
    """引用或衍生方法没有独立的授权捷径，任一依赖不可见都不返回。"""
    return not db.execute("""WITH RECURSIVE sources(id) AS (
        SELECT ? UNION SELECT parent FROM related JOIN sources ON child=sources.id)
        SELECT 1 FROM sources LEFT JOIN memory USING(id) LEFT JOIN access a
        ON sources.id=a.id AND a.host=? WHERE a.id IS NULL OR withdrawn OR
        (until_day<>'' AND until_day<?) LIMIT 1""", (uid, host, today)).fetchone()


def select(db, host, fetch, query, *, source=None, agent=None, project=None, since=None,
           until=None, history=False, opening=False, fuzzy=False, now=None, sort="relevance"):
    """先以日期、权限、状态、来源和词项缩小候选，最后读选中原件并复核。"""
    now = now or dt.datetime.now().astimezone()
    today = now.date().isoformat()
    history = history or bool(_HISTORY.search(query)) or source == "daily"
    raw = bool(_QUOTE.search(query))
    if raw and source in (None, "all"):
        source = "raw"
    if not since and not until and not opening:
        day = re.search(r"\d{4}-\d{2}-\d{2}", query)
        if day or "昨天" in query or "今天" in query:
            since = until = day[0] if day else (now.date() - dt.timedelta(days=int("昨天" in query))).isoformat()
            query = query.replace(day[0] if day else "昨天" if "昨天" in query else "今天", "")
            history = True
    if since and not timestamp(since)[0] or until and not timestamp(until)[0]:
        return []
    focus = _focus(query)
    variants = list(_variants(focus)) if fuzzy else [focus]
    words = {t for q in variants for t in shadow._terms(q)}
    if len(words) > 64 or (focus and not words):
        return []
    rows, material, recents, provenance = {}, [], {}, {}
    # 以时刻为界时不臆测仅有日期的发言时分。跨时区筛选不能先按当地日历截掉。
    after = timestamp(since)[1] if since and len(since) > 10 else ""
    before = timestamp(until)[1] if until and len(until) > 10 else ""
    candidates = _candidates(db, host, words, source, agent, since if not after else "", until if not before else "",
                             project and project.casefold(), history, opening, today)
    for row in candidates:
        uid = row["id"]
        if (after or before) and (len(row["moment"]) <= 10 or
                                  after and row["moment"] < after or before and row["moment"] > before):
            continue
        if not allowed(db, uid, host, today):
            continue
        if row["context"] and not (raw or source in ("raw", "turns", "daily")
                                   or triage.requested_context(row["context"], query)):
            continue
        if opening or source == "recent":
            stamp = row["stamp"]
            if not timestamp(stamp)[0] or _DATE.fullmatch(stamp):
                continue
            moment = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            age = now - (moment if moment.tzinfo else moment.astimezone())
            active = row["state"] == "open"
            if age.total_seconds() < 0 or (age.days >= (7 if active else 1)
                                          and (not active or opening)):
                continue
            if opening:
                bucket = "open" if active else "recent"
                if bucket in recents:
                    continue
                recents[bucket] = uid
        record = fetch(row)
        rows[uid] = row
        provenance[uid] = {k: record[k] for k in ("relay", "reported_by", "experienced_by", "event_at")
                           if record.get(k) and not (k == "experienced_by" and row["context"] == "quote")}
        material.append((uid, record.get("title", ""), record["text"]))
        if opening and len(recents) == 2:
            break
    if not words or sort == "newest":
        hits = [(uid, title, next(shadow._passages(body), "")) for uid, title, body in material
                if not words or any(q.casefold() in body.casefold() for q in variants)]
    else:
        hits = [hit for q in variants for hit in shadow._rank(q, material)]
    results, seen = [], set()
    # 单个数字被旧分词器过滤；它仍可能是门牌等关键区别，不能命中邻项。
    numbers = set(re.findall(r"(?<![a-zA-Z0-9])\d+(?![a-zA-Z0-9])", focus))
    attribute = re.search(r"项目的?(.{2,16}?)(?:是?多少|是?什么|在哪|如何|怎么|$)", focus)
    for uid, title, part in hits:
        content = title + "\n" + part
        if numbers and not numbers.issubset(re.findall(r"(?<![a-zA-Z0-9])\d+(?![a-zA-Z0-9])", content)):
            continue
        if attribute and attribute[1] not in ("最新决定", "决定", "进展", "情况", "状态"):
            required = set(shadow._terms(attribute[1]))
            if required and not required.intersection(shadow._terms(content)):
                continue
        if uid in seen or not part:
            continue
        seen.add(uid)
        row = rows[uid]
        item = dict(text=part, agent=row["agent"], speaker=row["speaker"], kind=row["kind"])
        item.update(provenance[uid])
        if row["stamp"]:
            item["ts"] = row["stamp"]
        if row["context"]:
            item["context_only"] = row["context"]
        if row["state"]:
            item["state"] = row["state"]
        if title:
            item["title"] = title[:80]
        results.append((uid, item))
    return results
