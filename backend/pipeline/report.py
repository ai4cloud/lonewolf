"""Self-contained local report. User data only enters escaped HTML text."""

import base64
import hashlib
import json
import re
from html import escape

from backend.research_view import (
    decisions,
    event_view,
    label,
    named,
    structured,
    summary,
)

DISCLAIMER = "本项目仅作为个人本地投研辅助、信息整理与复盘学习工具，不包含任何自动实盘下单功能，不构成任何投资建议。"

HEAD = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>LoneWolf · 阅读底稿</title>
<style>
body{max-width:1100px;margin:auto;padding:24px max(4%,12px);font:14px/1.65 "PingFang SC","Hiragino Sans GB","Microsoft YaHei",system-ui,sans-serif;color:#1f2937;background:#f6f7f9;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}
article,section,.panel{background:white;padding:12px 16px;border:1px solid #e5e7eb;border-radius:8px;margin:10px 0;box-shadow:0 1px 2px rgb(15 23 42 / 4%)}
h1,h2,h3,h4{color:#111827;line-height:1.3}a,.brand{color:#0f4c5c}.brand{font-weight:800;letter-spacing:.12em}small,dt,footer{color:#586576}header{border-bottom:1px solid #dce3e9;padding-bottom:14px}h1{font-size:30px;margin:8px 0}pre,blockquote{white-space:pre-wrap;font:inherit;margin:1em 0}
button,textarea{font:inherit;border:1px solid #aacac7;border-radius:6px;background:white;padding:.3rem .7rem;margin-right:.5rem}
textarea{width:95%}button:hover,button.active{background:#00685f;color:white}
ul{padding-left:20px}dl,dd{margin:0}:target,:focus-visible{outline:2px solid #0d6e6e;outline-offset:2px}summary,button{cursor:pointer}
.metrics,.brief,.comparison{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
.metrics{grid-template-columns:repeat(4,minmax(0,1fr))}.brief article,.metrics section{margin:0}
.brief article{border-top:3px solid #9babb8}.brief .warn{border-top-color:#b45309}.brief .picks{border-top-color:#0d6e6e}
.reverse,.brief .reverse{border-color:#efb6b3;border-top:3px solid #dc2626;background:#fff8f7}
.pending{background:#fffbeb;color:#974709}.comparison>div,.pending{padding:8px 10px;border-radius:5px}
.comparison>div{background:#f6f7f9}.count{font-size:12px;color:#586576}.metric-value{color:#0f4c5c;font-size:22px;font-weight:700}
@media(max-width:680px){.metrics{grid-template-columns:repeat(2,minmax(0,1fr))}.brief,.comparison{grid-template-columns:minmax(0,1fr)}article,section,.panel{padding:9px 11px}}
</style><body>"""

SCRIPT = """<script>
const votes=new Map(), out=document.querySelector('textarea'), start=Date.now();
function update(){
 const seconds=Math.floor((Date.now()-start)/1000);
 out.value=JSON.stringify({run_id:document.querySelector('main').id, seconds, votes:[...votes.values()]});
}
document.querySelectorAll('button[data-action]').forEach(b=>b.onclick=()=>{
 const item=b.parentElement.id, action=b.dataset.action;
 let detail='';
 if(action==='missed'){detail=prompt('补录遗漏的材料或线索');if(!detail)return;}
 votes.set(item,{item,action,detail});
 b.parentElement.querySelectorAll('button').forEach(x=>x.classList.toggle('active',x===b));
 update();
});
document.querySelector('#export').onclick=()=>{update();out.select()};
</script>"""


def csp_hash(value):
    return (
        "sha256-" + base64.b64encode(hashlib.sha256(value.encode()).digest()).decode()
    )


HEAD = HEAD.replace(
    "style-src 'unsafe-inline'",
    f"style-src '{csp_hash(HEAD.split('<style>')[1].split('</style>')[0])}'",
).replace("script-src 'unsafe-inline'", f"script-src '{csp_hash(SCRIPT[8:-9])}'")


def controls(item):
    return f'<div id="{escape(item)}"><button data-action="useful">有用</button><button data-action="noise">噪音</button><button data-action="missed">漏报补录</button></div>'


def evidence(refs, ident):
    links = []
    details = []
    for n, r in enumerate(refs):
        key = f"{ident}-{n}"
        label = escape(
            " · ".join(
                f"{k}={v}"
                for k, v in r.items()
                if k.endswith("_id") or k in ("version", "anchor")
            )
        )
        links.append(f'<a href="#{key}">{n + 1}. {label}</a>')
        details.append(
            f'<section id="{key}"><b>{label}</b><pre>{escape(r["text"])}</pre><a href="#{ident}">返回</a></section>'
        )
    return "<br>".join(links), "".join(details)


def render(session, run, events, cp, gaps, rule, technical=None):
    negatives = [e for e in events if e.event_direction == "NEGATIVE_UPDATE"]
    picks = {}
    for e in [] if technical else events:
        if e.status == "RESEARCHED" and e.verification_level in (
            "VERIFIED_FILING",
            "CROSS_VERIFIED",
        ):
            ticker = json.loads(e.tickers_json)[0]
            if ticker not in picks:
                picks[ticker] = e.fact_summary.replace("\n", " ")[:80]
    picks = [
        f"{k} · {v}" for k, v in list(picks.items())[: rule["brief_top_picks_max"]]
    ]
    lines = [
        f"{run.cutoff} · 本人单聊预览 · 星球 {cp.last_run_status} "
        + (
            "有缺页 " + " · ".join(g for g in gaps if g.startswith("星球缺页"))
            if cp.gap_note
            else "未启用"
            if cp.last_run_status == "DISABLED"
            else "无缺页"
        ),
        "① 持仓与关注反证变化",
    ]
    lines.extend(
        [
            ("优先 " if e.priority else "")
            + e.tickers_json
            + " "
            + e.fact_summary.replace("\n", " ")
            for e in negatives
        ]
        or ["本批已读材料未见反向变化"]
    )
    if technical:
        lookup = {e.event_id: e for e in events}
        picks = [
            json.loads(lookup[key].tickers_json)[0]
            + " · "
            + lookup[key].fact_summary.replace("\n", " ")[:80]
            for key in technical["picks"]
        ]
        lines.append(f"② 今日精选 {len(picks)} 只")
        if "background" in technical:
            lines.append(technical["background"])
    else:
        lines.append(f"② 今日精选 {len(picks)} 只（M1a 未做行情/技术筛选，仅事件）")
    reason = "已读材料无硬催化" if not events else "本批无完成精研且通过来源核验的事件"
    if technical:
        reason = technical["reason"]
    if not rule["brief_top_picks_max"]:
        reason = "规则将展示名额设为零"
    if cp.gap_note:
        reason += "，存在缺页，无法判断未读范围"
    lines.append("\n".join(picks) or reason)
    if technical and "background" not in technical:
        # A data gap must not bury verified event changes behind an empty list.
        updates = [
            e
            for e in events
            if e.event_direction == "POSITIVE" and e.status == "RESEARCHED"
        ]
        if updates:
            lines.append("事件摘要（未做技术筛选）")
            lines.extend(
                f"{e.tickers_json} {e.verification_level} {e.fact_summary.replace(chr(10), ' ')[:80]}"
                for e in updates[:5]
            )
    if technical:
        lines += [
            "③ 重要但被技术规则拦截",
            *(technical["blocked"] or ["无技术拦截记录"]),
        ]
    else:
        lines.append("③ 重要但被技术规则拦截（技术拦截 M1b 启用）")
    lines.append("④ 采集/解析缺口与待核项")
    lines.extend(["PENDING_REVIEW " + g for g in gaps] or ["已启用渠道无已知缺口"])
    lines.append(DISCLAIMER)
    run.brief = safe("\n".join(lines))
    render_html(session, run, events, gaps, technical)


def human(value):
    return escape(label(str(value)))


def content(value):
    if isinstance(value, list):
        return (
            "<ul>" + "".join(f"<li>{content(item)}</li>" for item in value) + "</ul>"
            if value
            else "—"
        )
    if isinstance(value, dict):
        return (
            "<dl>"
            + "".join(
                f"<dt>{human(key)}</dt><dd>{content(item)}</dd>"
                for key, item in value.items()
            )
            + "</dl>"
        )
    return "—" if value is None or value == "" else human(value)


def render_html(session, run, events, gaps, technical):
    session.flush()
    projected = [event_view(e) for e in events]
    routes = decisions(session, run, projected)
    coverage = json.loads(run.coverage_json)
    brief = structured(session, run, projected, gaps, coverage)
    kpis = summary(session, run, coverage, projected, routes, gaps)
    names = named(session, run, projected)

    def ticker_list(codes):
        return (
            "、".join(
                f"{names[code]} {code}" if code in names else code for code in codes
            )
            or "待识别"
        )

    def metric(title, value, detail):
        return f'<section><small>{human(title)}</small><div class="metric-value">{human(value)}</div><small>{human(detail)}</small></section>'

    def fee(key):
        value = kpis[key]
        if value is None:
            return "—"
        whole, _, fraction = value.partition(".")
        return f"¥{whole}.{fraction.ljust(2, '0')}"

    def brief_list(items):
        return (
            "<ul>"
            + "".join(
                f'<li><a href="#event-{escape(e["event_id"])}">{human(ticker_list(e["tickers"]))}</a> · '
                + human(e.get("state", e["verification_level"]))
                + (f" · {human('、'.join(e['reasons']))}" if e.get("reasons") else "")
                + f"<p>{escape(e['fact_summary'])}</p></li>"
                for e in items
            )
            + "</ul>"
            if items
            else "<p>本批暂无记录</p>"
        )

    noise_rate = f"{kpis['noise_rate']:.1%}" if kpis["noise_rate"] is not None else "—"
    report = [
        HEAD,
        f'<main id="{escape(run.run_id)}"><header><span class="brand">LONEWOLF</span>'
        f"<h1>批次投研简报</h1><small>{human(kpis['mode_label'])} · {escape(run.cutoff)} · 规则 {escape(run.rules_version)}</small></header>",
        '<div class="metrics">',
        metric(
            "本批处理",
            f"{kpis['inputs']} 篇",
            f"过滤 {kpis['noise']} 篇 · 降噪 {noise_rate}",
        ),
        metric(
            "精研事件",
            f"{kpis['researched']} 条",
            f"正向 {kpis['positive']} · 反向精研 {kpis['negative']} · 反向预警 {kpis['reverse_alerts']}",
        ),
        metric(
            "当日模型估算费用",
            fee("day_cost_cny") + " / " + fee("budget_cny"),
            "本批 " + fee("run_cost_cny") + " · 剩余 " + fee("remaining_cny"),
        ),
        metric(
            "采集与缺口", f"{kpis['pending']} 项待核", "星球 · " + kpis["zsxq_status"]
        ),
        '</div><h2>批次简报</h2><div class="brief">',
        f'<article class="{"reverse" if brief["negatives"] else ""}"><h3>持仓与关注反证 <span class="count">{len(brief["negatives"])}</span></h3>{brief_list(brief["negatives"])}</article>',
        f'<article class="picks"><h3>今日精选 {len(brief["picks"])} 只</h3>'
        + (
            ""
            if brief["technical_ready"]
            else "<p>仅列已核验正向事件，未做行情技术筛选。</p>"
        )
        + brief_list(brief["picks"])
        + "</article>",
        f'<article class="warn"><h3>技术规则拦截 <span class="count">{len(brief["blocked"])}</span></h3>{brief_list(brief["blocked"])}</article>',
        f'<article class="warn"><h3>采集缺口与待核 <span class="count">{len(gaps)}</span></h3>'
        + (
            "".join(
                f"<h4>{human(group['category'])}</h4>{content(group['items'])}"
                for group in brief["gaps"]
            )
            or "<p>已启用渠道无已知缺口</p>"
        )
        + "</article></div>",
    ]
    if technical and technical.get("background"):
        background, _, raw_macro = technical["background"].partition(" · 宏观背景 ")
        report.append(f"<p>{human(background)} · 宏观背景</p>")
        if raw_macro and (macro := json.loads(raw_macro)):
            report.append(
                '<details class="panel"><summary>查看宏观指标</summary>'
                + content(macro)
                + "</details>"
            )
    appendix = []
    report.append(f'<h2>事件精研 <span class="count">{len(events)} 条</span></h2>')
    for e in projected:
        ident = "event-" + escape(e["event_id"])
        links, detail = evidence(e["evidence_refs"], ident)
        appendix.append(detail)
        reverse = e["event_direction"] == "NEGATIVE_UPDATE"
        report.append(
            f'<article id="{ident}" class="{"reverse" if reverse else ""}">'
            f"<h3>{human(ticker_list(e['tickers']))} · {human(e['category'])} · {human(e['event_direction'])}</h3>"
            f"<small>{human(e['verification_level'])} · {human(e['status'])} · {e['signal_score']} 分</small>"
        )
        sources = " · ".join(key.replace("::", " / ") for key in e["source_keys"])
        attribution = f"署名信源 {e['source_count']} 组"
        if sources:
            attribution += f" · {sources}"
        fact_count = (
            f"原始事实计数 {e['original_fact_count']}（{e['original_fact_basis']}）"
        )
        report.append(
            f"<p><small>{escape(attribution)} · {escape(fact_count)}</small></p>"
        )
        if technical and e["event_id"] in technical["cards"]:
            report.append(
                "<details><summary>双组技术记录</summary><pre>"
                + human(technical["cards"][e["event_id"]])
                + "</pre></details>"
            )
        if e["parent_event_id"]:
            report.append(
                f"<details><summary>关联原事件</summary><code>{escape(e['parent_event_id'])}</code></details>"
            )
        report.append(f"<blockquote>{escape(e['fact_summary'])}</blockquote>")
        if e["facts"]:
            report.append("<details><summary>逐字事实摘录</summary><ul>")
            for f in e["facts"]:
                i = int(f["evidence_ref"])
                report.append(
                    f'<li>{human(f["level"])} <a href="#{ident}-{i}">{escape(f["quote"])}</a></li>'
                )
            report.append("</ul></details>")
        for title, key in [("弹性测算", "elasticity"), ("推断假设", "assumptions")]:
            if e[key]:
                report.append(f"<h4>{title}</h4>{content(e[key])}")
        report.append('<div class="comparison">')
        for title, key in [
            ("强制反证", "counterarguments"),
            ("证伪条件", "falsification_conditions"),
        ]:
            report.append(f"<div><h4>{title}</h4>{content(e[key])}</div>")
        report.append("</div>")
        if e["pending_fields"]:
            report.append(
                f'<div class="pending"><h4>待核项</h4>{content(e["pending_fields"])}</div>'
            )
        report.append(f"<p>{links}</p>" + controls(e["event_id"]) + "</article>")
    report.append(
        f'<details class="panel"><summary>全量帖子去向 · {len(routes)} 篇</summary>'
    )
    for i, d in enumerate(routes):
        ident = f"post-{i}"
        links, detail = evidence(d["refs"], ident)
        appendix.append(detail)
        report.append(
            f'<section id="{ident}"><p>{human(d["reason"])} · {human(d["broker_org"])} / {human(d["analyst_team"])}</p>'
            f"<small>{human(d['credibility_tag'])} · {human(d['source_channel'])}</small>{content(d['scores'])}<p>{links}</p></section>"
        )
    report.append("</details>")
    report.append(
        "<h2>批次反馈</h2>"
        + controls("batch")
        + '<p>点击导出，复制 JSON 到 <code>lonewolf feedback</code>，回车保存。阅读时间从打开页面算起。</p><button id="export">导出反馈 JSON</button><textarea readonly></textarea></main>'
    )
    run.html = safe(
        "".join(
            report
            + [
                "<h2>原始证据</h2>",
                *appendix,
                SCRIPT,
                f"<footer>{DISCLAIMER}</footer></body></html>",
            ]
        )
    )


def safe(text):
    return re.sub(r"(?i)https?://[^\s<>]+", "[链接已隐去]", text)
