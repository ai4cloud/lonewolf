"""Self-contained local report. User data only enters escaped HTML text."""

import json
import re
from html import escape

from sqlmodel import select

from backend.store import Decision, Topic

DISCLAIMER = "本项目仅作为个人本地投研辅助、信息整理与复盘学习工具，不包含任何自动实盘下单功能，不构成任何投资建议。"

HEAD = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>LoneWolf · 阅读底稿</title>
<style>
body{max-width:900px;margin:auto;padding:2rem 5%;font:16px/1.7 system-ui;color:#153042;background:#f3f6f6;overflow-wrap:anywhere}
article,section{background:white;padding:1rem 1.6rem;border-radius:10px;margin:1rem 0}
h1,h2,a{color:#00685f}pre,blockquote{white-space:pre-wrap;font:inherit;margin:1em 0}
button,textarea{font:inherit;border:1px solid #aacac7;border-radius:6px;background:white;padding:.3rem .7rem;margin-right:.5rem}
textarea{width:95%}button:hover,button.active{background:#00685f;color:white}
:target{outline:3px solid #df9b37}summary,button{cursor:pointer}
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


def controls(item):
    return f'<div id="{item}"><button data-action="useful">有用</button><button data-action="noise">噪音</button><button data-action="missed">漏报补录</button></div>'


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
    report = [
        HEAD,
        f'<main id="{run.run_id}"><h1>LoneWolf · 事件阅读</h1><small>规则 {escape(run.rules_version)} · {run.run_id}</small><section><pre>{escape(run.brief)}</pre></section>',
    ]
    appendix = []
    names = {
        "major_order": "订单与中标",
        "earnings_surprise": "业绩变化",
        "price_hike": "产品涨价",
        "capacity_ramp": "产能放量",
        "other": "其他变化",
    }
    report.append(
        "<nav>"
        + " · ".join(
            f'<a href="#event-{e.event_id}">{escape("、".join(json.loads(e.tickers_json)) or "待识别")} {names[e.category]}</a>'
            for e in events
        )
        + "</nav>"
    )
    for e in events:
        ident = "event-" + e.event_id
        links, detail = evidence(json.loads(e.evidence_refs_json), ident)
        appendix.append(detail)
        ticker = "、".join(json.loads(e.tickers_json)) or "待识别"
        report.append(
            f'<article id="{ident}"><h2>{escape(ticker)} · {names[e.category]} · {e.status}</h2>'
        )
        report.append(
            f"<small>{e.verification_level} · {e.signal_score} 分 · 署名来源 {e.source_count} · 原始事实 {e.independent_source_count}</small>"
        )
        if technical and e.event_id in technical["cards"]:
            report.append("<pre>" + escape(technical["cards"][e.event_id]) + "</pre>")
        if e.parent_event_id:
            report.append(f"<p>关联原事件 {e.parent_event_id}</p>")
        report.append(f"<blockquote>{escape(e.fact_summary)}</blockquote>{links}")
        for f in json.loads(e.facts_json):
            i = f["evidence_ref"]
            report.append(
                f'<p>事实摘录 · {f["level"]} <a href="#{ident}-{i}">{escape(f["quote"])}</a></p>'
            )
        for label, value in [
            ("弹性测算", e.elasticity),
            ("推断假设", e.inferred_impact_and_assumptions),
            ("反证", e.counterarguments_json),
            ("证伪条件", e.falsification_conditions),
            ("待核", e.pending_fields_json),
        ]:
            if value and value != "[]":
                report.append(f"<p>{label} · {escape(value)}</p>")
        report.append(controls(e.event_id) + "</article>")
    report.append("<h2>全量帖子去向</h2>")
    for d, t in session.exec(
        select(Decision, Topic)
        .join(Topic, Topic.id == Decision.topic_pk)
        .where(Decision.run_id == run.run_id)
    ):
        ident = f"post-{t.id}"
        links, detail = evidence(json.loads(d.refs_json), ident)
        appendix.append(detail)
        report.append(
            f'<section id="{ident}">{links}<p>{escape(d.reason)} · {escape(t.broker_org)} / {escape(t.analyst_team)}</p><small>{escape(d.scores_json)}</small></section>'
        )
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
