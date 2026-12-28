"""Shareable, script-free offline summary. No titles, IDs, user text or external resources."""
from __future__ import annotations

from html import escape

from core.shadow import CORE_LIMIT
from .receipts import HOSTS

_STATES = {"unobserved": "未知", "completed": "已完成", "unchanged": "无变更",
           "changed": "已更新", "failed": "失败", "not_started": "未启动"}
_HOSTS = ("Codex", "Antigravity", "Hermes")
_FILTERS = {"repeat": "会话重复", "duplicate": "已有同文", "scope": "范围外或待核",
            "expired": "已过期", "context": "语境不符", "budget": "超过预算",
            "ambiguous": "别名不明", "stale": "旧快照"}


def _amount(n):
    if n is None:
        return "未知"
    return f"{n:,}"


def _delta(n):
    if n is None:
        return "无上代数据"
    return f"{n:+,} B" if n else "持平"


def _status(value):
    tone = "bad" if value == "failed" else "ok" if value in ("completed", "changed", "unchanged") else ""
    return f'<span class="tag {tone}">{_STATES.get(value, "未知")}</span>'


def _host(name, info):
    kind = "补充入口" if name == "Hermes" else "共享来源" if info["shared"] else "候选入口"
    stamp = info["collected_at"]
    when = escape(stamp[:16].replace("T", " ")) if stamp else "未知"
    cap = info["synthesis_bytes"]
    return f"""<article><h3><i></i>{name}</h3><small>{kind}</small>
    <dl><dt>上次采集 · UTC</dt><dd>{when}</dd>
    <dt>夜间整理</dt><dd>{_status(info["night"])}</dd>
    <dt>综合稿</dt><dd>{_amount(cap)}{" B" if cap is not None else ""}</dd>
    <dt>相对上代</dt><dd>{_delta(info["delta"])}</dd>
    <dt>待复核</dt><dd>{_amount(info["pending"])}</dd></dl>
    <div class="metrics"><div>调用<b>{_amount(info["attempts"])}</b></div>
    <div>返回片段<b>{_amount(info["delivered"])}</b></div>
    <div>拦下重复<b>{_amount(info["duplicates"])}</b></div>
    <div>Token<b>{_amount(info["tokens"])}</b></div></div></article>"""


def html(report):
    hosts = report["hosts"]
    cards = "".join(_host(title, hosts[host]) for host, title in zip(HOSTS, _HOSTS))
    stats = "".join(f'<div><b>{_amount(report[key])}</b>{title}</div>' for key, title in
                    (("pending", "待核条目"), ("conflicts", "冲突条目"), ("copies", "同文组"), ("blocked", "已拦截")))
    reasons = ""
    for key, label in _FILTERS.items():
        readings = "".join(f'<td>{_amount(hosts[h]["filtered"][key])}</td>' for h in HOSTS)
        reasons += f"<tr><th>{label}</th>{readings}</tr>"
    core = report["core_bytes"]
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>Dreamory · 记忆运行概览</title><style>{_CSS}</style></head>
<body><header><div class="brand"><i></i>Dreamory</div><small>隔离副本　/　只读</small></header>
<main><div class="lead"><h1>记忆运行概览</h1><div>本代夜间整理　{_status(report["night"])}</div></div>
<section class="top"><div class="total">综合稿合计
<strong>{_amount(report["synthesis_bytes"])} <small>字节</small></strong>
相对上代　{_delta(report["delta"])}</div>
<div class="total">核心记忆<strong>{_amount(core)} <small> / {CORE_LIMIT:,} 字节</small></strong>
<progress aria-label="核心记忆容量使用" max="{CORE_LIMIT}" value="{core}"></progress></div>
<div class="counts">{stats}</div></section>
<div class="lead"><h2>三个宿主</h2><small>仅统计本代演练</small></div>
<section class="hosts">{cards}</section>
<p>同一来源的容量和待核条目只汇总一次。采集时间来自已匹配的样本，不代表正式宿主在线。
零次调用表示本代没有提供对应的演练记录。</p>
<details><summary>查看过滤原因</summary>
<table><thead><tr><th>原因</th><th>Codex</th><th>Antigravity</th><th>Hermes</th></tr></thead>
<tbody>{reasons}</tbody></table><p>各环节的计数对象可能是条目、片段或重复请求，不能直接相加。拦下重复只统计会话去重。</p></details>
<footer>未连接正式宿主 · Token 仅计候选响应 · 不含原文、会话号和条目编号</footer>
</main></body></html>"""


_CSS = """
*{box-sizing:border-box}
body{margin:0 auto;padding:0 32px;color:#162e34;background:#f5f7f7;max-width:1170px;
font:14px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC",system-ui,sans-serif;font-variant-numeric:tabular-nums}
header,.brand,.lead,h3{display:flex;align-items:center}
header,.lead{justify-content:space-between;gap:8px;flex-wrap:wrap}
header{height:74px;border-bottom:1px solid #dbe2e2}
.brand{font:600 23px Georgia,serif;gap:10px}
.brand i{background:#147469;border-radius:50%;width:25px;height:25px;position:relative}
.brand i:after{content:"";position:absolute;top:-2px;left:8px;background:#f5f7f7;width:20px;height:20px;border-radius:50%}
h1,h2,h3,p,dl,dd{margin:0}h1{font-size:30px}h2{font-size:20px}h3{font-size:19px;gap:9px}
h3 i{width:9px;height:9px;border-radius:3px;background:#4976c2}
article:nth-child(2) i{background:#9369bc}article:nth-child(3) i{background:#c77c43}
small,.lead div,p,dt,footer{color:#546771;font-size:13px}
.lead{margin:24px 0 14px}.tag{display:inline-block;color:#415762;background:#e8edef;
padding:3px 10px;border-radius:20px;font-size:13px;line-height:1.5}
.ok{background:#daf3e9;color:#08644d}.bad{background:#fbe5dd;color:#9b2a0b}
section,.counts,.metrics,dl{display:grid;gap:16px;grid-template-columns:repeat(3,minmax(0,1fr))}
.top{background:#123c40;color:#e3f4ef;padding:24px 26px;border-radius:20px;align-items:center;
grid-template-columns:1fr 1fr 1.7fr;gap:26px}
.total{font-size:13px}.total strong{display:block;color:white;font-size:29px;margin:3px 0}
.total small{color:#d0e7e2;font-weight:400}progress{width:100%;height:9px;accent-color:#8de1c8;border:0}
progress::-webkit-progress-bar{border-radius:9px;background:#406264}
progress::-webkit-progress-value{background:#8de1c8;border-radius:9px}
.counts,.metrics{grid-template-columns:repeat(4,1fr);font-size:12px;text-align:center;gap:8px}
b{display:block;font-size:19px;font-weight:600}.counts b{font-size:26px;color:white}
.counts{border-left:1px solid #426569;padding:12px 0 12px 20px}
article,details{background:white;border:1px solid #dfe7e7;border-radius:16px;padding:20px 22px}
dl{grid-template-columns:auto 1fr;align-items:center;gap:9px 7px;margin:17px 0 19px}
dd{text-align:right;font-weight:500}.metrics{color:#526772;padding-top:16px;border-top:1px solid #e4eaea}
.metrics b{font-size:17px;color:#19343a;overflow-wrap:anywhere}
p{line-height:1.8;margin:14px 0 18px}details{padding:13px 20px}summary{cursor:pointer;font-weight:600}
table{width:100%;text-align:right;margin-top:12px;border-collapse:collapse}
th:first-child{text-align:left}td,th{border-top:1px solid #e6ecec;padding:7px 0}
footer{font-size:12px;text-align:center;margin:20px 0}
@media(max-width:930px){.hosts{grid-template-columns:1fr}body{max-width:700px;padding:0 18px}
.top{grid-template-columns:1fr 1fr;gap:18px;padding:18px}.counts{grid-column:1/-1;border:0;
border-top:1px solid #426569;padding:12px 0 0}.total strong{font-size:21px}.total small{font-size:11px}
h1{font-size:24px}.lead{margin:16px 0 10px}header{height:60px}article{padding:16px 18px}
table{font-size:12px}}
@media(max-width:460px){.total small{display:block}details{padding:12px}.lead div{width:100%}}
"""
