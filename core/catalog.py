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
    historical INTEGER, until_day TEXT, withdrawn INTEGER DEFAULT 0, current INTEGER DEFAULT 1,
    curated TEXT DEFAULT '', choice INTEGER DEFAULT 0, legacy TEXT DEFAULT '', topic TEXT DEFAULT ''
);
CREATE INDEX timeline ON memory(day,moment,agent,stream,position);
CREATE INDEX versions ON memory(subject,moment);
CREATE INDEX kind ON memory(kind,current);
CREATE INDEX cross_host ON memory(topic, current, moment);
CREATE TABLE migrated(root TEXT PRIMARY KEY, generation TEXT) WITHOUT ROWID;
CREATE TABLE access(id TEXT, host TEXT, basis TEXT DEFAULT 'manual', PRIMARY KEY(host,id)) WITHOUT ROWID;
CREATE TABLE related(child TEXT, parent TEXT, PRIMARY KEY(child,parent)) WITHOUT ROWID;
CREATE VIRTUAL TABLE terms USING fts5(tokens, content='', detail=none, tokenize="unicode61 tokenchars '_./:-'" );
"""
KINDS = ("raw", "daily", "decision", "fact", "fix", "summary", "practice")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_COMPLETION = re.compile(r"已完成|通过测试|测试通过|待测试|修复|待验收|待发布")
_PROJECT = re.compile(r"(?:[\w-]{2,32}\s*项目|项目[：:「《]|开发|部署|版本|代码|验收|测试|发布|接口)", re.I)
# 明确限制传播的原话优先于已开通的项目流，也不得进入晨报或可选复核。
_LOCAL_ONLY = re.compile(
    r"(?:不|别|勿|禁止|拒绝|不可|严禁).{0,12}(?:分享|共享|同步|转发|转述|告诉|公开|外传|对外|广播|发给|传给)"
    r"|(?:仅|只)(?:限|让|给|允许)?(?:我|你|本人|自己|本助手|当前助手)(?:可见|知道|可知|看|读)"
    r"|(?:仅|只)在(?:这[里儿]|本地|本会话)|(?:保留|留|存)在本地|私密|隐私|保密|机密"
    r"|(?:do\s+not|don['’]t|never)\s+(?:share|forward|disclose|sync)\b|\bkeep\s+(?:this\s+)?private\b", re.I)
_SPOKEN = re.compile(
    r"^(?:请问|请|(?:能不能|能|可以|麻烦)?帮(?:我|忙)|这次|需要|我想(?:知道)?|查询|查查|查一下|"
    r"(?:回忆|回顾|复核)一下|复核|关于|想知道|告诉我|我当时|我说过|我们|现在|目前|最近|昨天|"
    r"今天|之前|以前|过去|原话|当时|最新的?)+")
_HISTORY = re.compile(r"当时|过去|原定|以前|旧版|历史|之前|曾经|\bhistory\b", re.I)
_QUOTE = re.compile(r"原话|原文|怎么说|谁说|逐字|原句|\bverbatim\b", re.I)
_QUOTE_TAIL = re.compile(r"(?:的?(?:原文|原话|原句|怎么说的?))+(?:是什么|是啥)?[？?。！!]*$")
_OPEN = re.compile(r"(?:我们|我|还|有|什么|哪些|啥|的|列出|看看){0,10}"
                   r"(?:事(?:情|项)?|任务)?(?:待办|待处理|未结|没(?:有)?做完|没(?:有)?完成|未完成|没办完|没解决|尚未解决)"
                   r"(?:的|任务|事(?:项|情)?|清单|有哪些|还有哪些|有什么|呢|吗|[？?。 ])*")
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
    if (kind == "raw" and not context and record["speaker"] == "user" and
            re.match(r"^(?:请|帮我|这次需要|我想)(?:查|核对|复核|看|回顾|确认一下)", text)):
        context = "proposal"
    task = organize.task_event(text) if record["speaker"] != "assistant" else None
    project = record.get("project", "")
    if not project:
        match = organize._NAMES.search(text)
        if match:
            project = next(filter(None, match.groups())).strip()
    if not project:
        direct = re.match(r"^([一-鿿]{2,12})项目", text.strip())
        if direct:
            project = direct[1]
    state, subject = "", record.get("subject", "")
    if task:
        state, name = task
        subject = "task/" + name
    elif not subject and kind in ("decision", "fact", "raw"):
        # 仅认有明确对象的改口。项目名本身不等于主题，同一项目可有许多决定。
        match = re.fullmatch(r"([^，。！？\n]{2,48}?)(?:已经|最后|现在|最终)?(?:决定采用|决定用|改用|改为|定为|确定为|选用)([^，。！？\n]+)[。]?", text)
        if match and record["speaker"] != "assistant":
            subject = "choice/" + match[1].strip()
    choice = bool(subject and not state and not context)
    if not subject and record["speaker"] == "user":
        preference = organize._preference(text.strip())
        if preference:
            subject = "preference/" + "/".join(preference[1:])
    if context:
        subject, state = "", ""
    topic = _key([project.casefold(), subject.casefold()]) if subject and project else ""
    if subject:
        subject = _key([record["owner"], project.casefold(), subject.casefold()])
    body = label + "\n" + text
    return dict(subject=subject, state=state, context=context, project=project.casefold(),
                choice=choice, topic=topic,
                private=bool(record.get("private") or organize.restricted(body) or _LOCAL_ONLY.search(body)))


def shareable(record):
    """只在操作者已授权的决定流内收窄范围。文字本身绝不创建权限。"""
    if (record.get("historical") or record["kind"] not in ("raw", "decision")
            or record["speaker"] not in ("user", "note") or record.get("depends")):
        return False
    text = record["text"]
    if not text.isprintable() or len(text) > 160 or re.search(
            r"私人|秘密|内部|家庭|家里|家人|父母|爸|妈|兄弟|姐姐|妹妹|女儿|儿子|孩子|同事|我的|姓名|乳名|"
            r"医疗|病历|病情|身份证|银行卡|卡号|工资|收入|住址|地址|电话|手机|微信|口令|密码|邮箱|"
            r"密钥|钥匙|令牌|凭证|告诉别|外传|保留本地|复诊|看诊|就诊|另外|顺带|顺便|还没|没决定|不一定|暂不|"
            r"secret|token|private|credential|password|api[-_ ]?key|\bkey\b|[?？;；，,：:/\\]|[。！!].|@|\d{8,}", text, re.I):
        return False
    attrs = attributes(record)
    return (not attrs["private"] and not attrs["context"] and not attrs["state"]
            and bool(re.fullmatch(r"(?:[\w-]{2,32}\s*项目|项目[「《][^」》]{2,32}[」》])"
                                  r".{0,36}(?:已决定|决定|改用|改为|定为|拍板|确定采用).+", text)))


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
         stream,subject,state,context,project,private,historical,until_day,choice,legacy,topic)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (uid, record["identity"], record["original"], digest, revision, record["owner"],
         record["agent"], record["speaker"], record["kind"], record["ts"], day, moment,
         record["order"], _key([record["agent"], record["session"]]), meta["subject"],
         meta["state"], meta["context"], meta["project"], meta["private"],
         bool(record.get("historical")), record.get("until", ""), meta["choice"], record.get("legacy", ""), meta["topic"]))
    db.execute("INSERT INTO terms(rowid,tokens) VALUES(?,?)",
               (cursor.lastrowid, _terms(record.get("title", "") + "\n" + record["text"])))
    if record["owner"]:
        basis = "import" if not revision and record.get("historical") and record["kind"] == "raw" else "manual"
        db.execute("INSERT INTO access VALUES(?,?,?)", (uid, record["owner"], basis))
    db.executemany("INSERT OR IGNORE INTO related VALUES(?,?)",
                   [(uid, parent) for parent in record.get("depends", [])])
    return meta["subject"], day


# current 标记整条链末端。如有未来日期，取截至查询日的末端（含撤回，避免回退到旧决定）。
_CURRENT = """(m.day='' OR m.day<=?) AND (m.current OR (m.subject<>'' AND m.id=(
    SELECT a.id FROM memory a WHERE a.subject=m.subject AND a.day<=?
    ORDER BY a.moment DESC, a.state IN ('done','cancelled') DESC, a.agent DESC,
             a.stream DESC, a.position DESC, a.identity DESC LIMIT 1)))"""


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
    for row in db.execute("""SELECT * FROM memory m WHERE """ + _CURRENT + """ AND NOT withdrawn AND context=''
        AND owner<>'' AND (kind IN ('decision','fact','summary') OR curated='preference' OR choice)
        AND (until_day='' OR until_day>=?) AND state=''
        ORDER BY owner, moment DESC, identity""", (dt.date.today().isoformat(),) * 3):
        if prev != row["owner"]:
            prev = row["owner"]
            out.append("\n## " + prev)
        out.append(_line(row, fetch(row)["text"]))
    return "\n".join(out) + "\n"


def practices(db, fetch):
    """按依据组展示一次。只写所有者本地投影，撤回最后一份依据后清空。"""
    out, groups = ["# Practices"], set()
    for row in db.execute("""SELECT * FROM memory WHERE NOT withdrawn AND context='' AND owner<>''
               AND kind IN ('fix','practice') AND (until_day='' OR until_day>=?)
               ORDER BY moment DESC, identity""", (dt.date.today().isoformat(),)):
        key = row["curated"] or row["id"]
        if key not in groups:
            groups.add(key)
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


def _candidates(db, host, words, source, agent, since, until, project, history, opening, today,
                *, open_only=False, raw_only=False, speaker="", decision_only=False):
    # 搜索语法只由分词器生成，所有运行时值绑定；不在未获准集合上做 BM25。
    clauses = ["a.host=?", "NOT m.withdrawn", "(m.until_day='' OR m.until_day>=?)"]
    args = [host, today]
    if not history:
        clauses.append(_CURRENT)
        args.extend([today, today])
    if open_only:
        clauses.append("m.state='open'")
    if decision_only:
        clauses.append("(m.choice OR m.kind IN ('decision','summary') OR a.basis='channel')")
    if speaker:
        clauses.append("m.speaker=?")
        args.append(speaker)
    if raw_only or source in ("raw", "turns"):
        clauses.append("m.kind='raw' AND a.basis<>'channel'")
    elif source in ("synthesis", "longterm"):
        clauses.append("(m.kind IN ('summary','decision','fact') OR m.choice OR m.curated='preference')")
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
    tables = "memory m JOIN access a ON a.id=m.id"
    if words:
        # 让 FTS 命中的行号驱动逐条查表。否则 SQLite 可能为每份授权重扫全部命中。
        tables = ("terms CROSS JOIN memory m ON m.rowid=terms.rowid "
                  "CROSS JOIN access a ON a.id=m.id")
        clauses.append("terms MATCH ?")
        args.append(" OR ".join('"' + w.replace('"', '""') + '"' for w in sorted(words)))
    if opening:
        clauses.append("m.context='' AND NOT m.private AND m.state NOT IN ('done','cancelled') "
                       "AND (m.state='open' OR m.kind IN ('decision','daily','fact','fix') OR m.subject<>'')")
    if not words and not opening and not open_only and not (
            since or until or source in ("daily", "recent", "practices")):
        return ()
    sql = "SELECT m.*,a.basis FROM " + tables + " WHERE " + " AND ".join(clauses)
    candidates = db.execute(sql + " ORDER BY m.moment DESC,m.agent,m.stream,m.position DESC,m.identity", args)
    if history:
        return candidates
    return (row for row in candidates if not row["topic"] or _latest(db, row, host, today))


def _latest(db, row, host, today):
    """同一项目决定在可读范围内只留一个现状。未授权端的同名项目不能覆盖它。"""
    newer = db.execute("""SELECT m.id FROM memory m JOIN access a ON m.id=a.id
        WHERE a.host=? AND m.topic=? AND m.owner<>? AND NOT m.withdrawn AND """ + _CURRENT + """
        AND (m.moment,m.agent,m.stream,m.position,m.identity) > (?,?,?,?,?)""",
        (host, row["topic"], row["owner"], today, today, row["moment"], row["agent"], row["stream"],
         row["position"], row["identity"]))
    return not any(allowed(db, item["id"], host, today) for item in newer)


def allowed(db, uid, host, today, *, fetch=None):
    """引用或衍生方法没有独立的授权捷径，任一依赖不可见都不返回。"""
    rows = db.execute("""WITH RECURSIVE sources(id) AS (
        SELECT ? UNION SELECT parent FROM related JOIN sources ON child=sources.id)
        SELECT m.*, a.host AS permit FROM sources s LEFT JOIN memory m ON s.id=m.id
        LEFT JOIN access a ON s.id=a.id AND a.host=?""", (uid, host))
    for item in rows:
        if (not item["permit"] or item["withdrawn"] or
                item["until_day"] and item["until_day"] < today):
            return False
        if fetch and item["id"] != uid:
            fetch(item)
    return True


def select(db, host, fetch, query, *, source=None, agent=None, project=None, since=None,
           until=None, history=False, opening=False, fuzzy=False, now=None, sort="relevance"):
    """先以日期、权限、状态、来源和词项缩小候选，最后读选中原件并复核。"""
    now = now or dt.datetime.now().astimezone()
    today = now.date().isoformat()
    if len(query) > 4096:
        return []
    history = history or bool(_HISTORY.search(query)) or source == "daily"
    raw = bool(_QUOTE.search(query))
    speaker = ""
    if raw:
        if source not in (None, "all", "raw", "turns", "daily", "recent"):
            return []
        if re.match(r"^(?:我关于|我在|我的|我说|我当时|我之前)", query):
            speaker = "user"
            query = re.sub(r"^我(?:关于|在|的|说过?的?)?", "", query)
        elif re.match(r"^(?:助手|你)(?:说|的|当时|之前|关于)", query):
            speaker = "assistant"
            query = re.sub(r"^(?:助手|你)(?:说过?的?|的|关于)?", "", query)
        if source in (None, "all"):
            source = "raw"
    if not since and not until and not opening:
        day = re.search(r"\d{4}-\d{2}-\d{2}", query)
        if day or "昨天" in query or "今天" in query:
            since = until = day[0] if day else (now.date() - dt.timedelta(days=int("昨天" in query))).isoformat()
            query = query.replace(day[0] if day else "昨天" if "昨天" in query else "今天", "")
            history = True
            if re.fullmatch(r"(?:请|帮我|回顾|一下|的|当天|发生了什么|有什么|做了什么|进展|日记|[？?。！! ]+)*", query):
                query = ""
    if since and not timestamp(since)[0] or until and not timestamp(until)[0]:
        return []
    focus = _focus(query)
    # 问已经拍板的决定，关键词形可能从“决定用”变成“改用”。不让助手回执替代结论。
    decision_only = not raw and "项目" in focus and (
        focus.endswith("决定") or bool(re.search(r"怎么定的?[呢吗？?。！!]*$", query.strip())))
    if decision_only:
        focus = re.sub(r"的?(?:最新|最后|当前)?决定$|(?:最后|最终|现在)$", "", focus).rstrip("，, ")
    open_only = bool(_OPEN.fullmatch(focus))
    if open_only:
        focus = ""
    elif raw:
        if speaker:
            focus = re.sub(r"^(?:说过?|提到过?|提过|讲过?)的?", "", focus)
        focus = _QUOTE_TAIL.sub("", focus).strip() or focus
    # 短原话的开头也可能是“现在”“过去”。只剩单字时保留原词，避免丢掉检索所需的双字词。
    if len(focus) == 1 and (raw or source in ("raw", "turns")):
        focus = _QUOTE_TAIL.sub("", query.strip()).strip() or focus
    name = re.match(r"^([a-zA-Z0-9_-]{2,64}|[一-鿿]{2,12})\s*项目", focus)
    variants = list(_variants(focus)) if fuzzy else [focus]
    words = {t for q in variants for t in shadow._terms(q)}
    if len(words) > 64 or (focus and not words):
        return []
    rows, material, recents, provenance = {}, [], {}, {}
    # 以时刻为界时不臆测仅有日期的发言时分。跨时区筛选不能先按当地日历截掉。
    after = timestamp(since)[1] if since and len(since) > 10 else ""
    before = timestamp(until)[1] if until and len(until) > 10 else ""
    scope = "daily" if not words and (after or before) and source in (None, "all") else source
    candidates = _candidates(db, host, words, scope, agent, since if not after else "", until if not before else "",
                             project and project.casefold(), history, opening, today,
                             open_only=open_only, raw_only=raw, speaker=speaker, decision_only=decision_only)
    for row in candidates:
        uid = row["id"]
        if (after or before) and (len(row["moment"]) <= 10 or
                                  after and row["moment"] < after or before and row["moment"] > before):
            continue
        if not allowed(db, uid, host, today, fetch=fetch):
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
    if not words:
        hits = [(uid, title, next(shadow._passages(body), "")) for uid, title, body in material]
    else:
        # 旧排序器把键作为最后的同分依据。使用已按时间和来源排列的序号，避免随机 UUID 决定先后。
        documents = [(i, title, body) for i, (_, title, body) in enumerate(material)]
        ranked = [hit for q in variants for hit in shadow._rank(q, documents)]
        if sort == "newest":
            ranked.sort(key=lambda item: item[0])
        hits = ((material[i][0], title, part) for i, title, part in ranked)
    results, seen, groups = [], set(), set()
    # 单个数字被旧分词器过滤；它仍可能是门牌等关键区别，不能命中邻项。
    numbers = set(re.findall(r"(?<![a-zA-Z0-9])\d+(?![a-zA-Z0-9])", focus))
    attribute = re.search(r"项目的?(.{2,16}?)(?:是?多少|是?什么|在哪|如何|怎么|$)", focus)
    for uid, title, part in hits:
        content = title + "\n" + part
        if name and name[1].casefold() not in content.casefold() and name[1].casefold() != rows[uid]["project"]:
            continue
        if numbers and not numbers.issubset(re.findall(r"(?<![a-zA-Z0-9])\d+(?![a-zA-Z0-9])", content)):
            continue
        if attribute and attribute[1] not in ("最新决定", "决定", "进展", "情况", "状态"):
            detail = re.sub(r"(?:的?(?:最新|目前|现在|最后|的)?决定|现在用|选用|改用)$", "", attribute[1])
            phrases = _variants(detail) if fuzzy else [detail]
            required = {w for q in phrases for w in shadow._terms(q)}
            if required and not required.intersection(shadow._terms(content)):
                continue
        if uid in seen or not part:
            continue
        seen.add(uid)
        row = rows[uid]
        if source == "practices" and row["curated"]:
            if row["curated"] in groups:
                continue
            groups.add(row["curated"])
        item = dict(text=part, agent=row["agent"], speaker=row["speaker"], kind=row["kind"])
        if row["basis"] == "channel":
            item["kind"] = "decision"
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
