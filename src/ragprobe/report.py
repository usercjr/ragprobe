"""Render results.json as one self-contained HTML page (no JavaScript, no external assets)."""
from __future__ import annotations

import html
import os
from collections import Counter, defaultdict

STAGE_LABEL = {'hit': '命中', 'retrieval_miss': '检索没排上', 'chunk_lost': '分块后对不上', 'parse_lost': '解析丢失'}
STAGE_COLOR = {'hit': '#2e7d32', 'retrieval_miss': '#f9a825', 'chunk_lost': '#ef6c00', 'parse_lost': '#c62828'}

CSS = """
body{font-family:-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;max-width:1100px;margin:24px auto;padding:0 16px;color:#222;line-height:1.55}
h1{font-size:24px}h2{font-size:19px;margin-top:36px;border-bottom:1px solid #ddd;padding-bottom:4px}
table{border-collapse:collapse;margin:8px 0;font-size:14px}th,td{border:1px solid #ddd;padding:4px 8px;text-align:left;vertical-align:top}
th{background:#f5f5f5}td.num{text-align:right;font-variant-numeric:tabular-nums}
.bar{display:flex;width:260px;height:14px;border-radius:3px;overflow:hidden}.bar div{height:100%}
.legend span{display:inline-block;margin-right:14px;font-size:13px}.legend i{display:inline-block;width:10px;height:10px;margin-right:4px;border-radius:2px}
.alert{background:#fff3e0;border-left:4px solid #ef6c00;padding:8px 12px;margin:8px 0}
.ok{background:#e8f5e9;border-left:4px solid #2e7d32;padding:8px 12px;margin:8px 0}
.muted{color:#777;font-size:13px}pre{white-space:pre-wrap;background:#fafafa;border:1px solid #eee;padding:6px;font-size:12.5px;max-height:160px;overflow:auto;margin:2px 0}
.best{background:#e8f5e9;font-weight:600}.worst{background:#ffebee}code{background:#f3f3f3;padding:0 3px;border-radius:3px}
"""


def e(x) -> str:
    return html.escape(str(x))


def _bar(c: dict) -> str:
    return '<div class="bar">' + ''.join(
        f'<div style="width:{c[s]}%;background:{STAGE_COLOR[s]}" title="{STAGE_LABEL[s]} {c[s]}%"></div>'
        for s in STAGE_LABEL) + '</div>'


def _legend() -> str:
    return '<div class="legend">' + ''.join(
        f'<span><i style="background:{STAGE_COLOR[s]}"></i>{STAGE_LABEL[s]}</span>' for s in STAGE_LABEL) + '</div>'


def _advice(res: dict) -> list[str]:
    tips = []
    combos = res['combos']
    lost = Counter(x['parser'] for x in res['lost_pages'])
    if not combos:
        return _route_tips(res) + _page_tips(res, lost)
    n = combos[0]['n']
    if 0 < n < 100:
        tips.append(f'只有 {n} 道题，<b>一道题就是 {100 / n:.1f} 分</b>。几分的差距可能只是一两道题，'
                    f'先看下面“题目去向”和“失败样例”里是哪几道题，再下结论；需要更可靠的数字就加大 --questions。')
    best = max(combos, key=lambda c: (c['recall@5'], -(c['sec_per_page'] or 0)))
    near = [c for c in combos if best['recall@5'] - c['recall@5'] <= 5]
    fastest = min(near, key=lambda c: c['sec_per_page'] if c['sec_per_page'] is not None else 1e9)
    caveat = (f'<br>但注意：{e(best["parser"])} 有 {lost[best["parser"]]} 页内容整页丢失，分数只覆盖能出题的页面，'
              f'丢掉的页如果是扫描件，根本不会出题，也就不会扣分。' if lost.get(best['parser']) else '')
    tips.append(f'分数最高的是 <b>{e(best["combo"])}</b>（Recall@5 {best["recall@5"]}）。'
                + (f'和它相差 5 分以内、而且最快的是 <b>{e(fastest["combo"])}</b>，题目不多时 5 分以内的差距可以当作噪声。'
                   if fastest is not best else '') + caveat)
    by_parser = defaultdict(list)
    for c in combos:
        by_parser[c['parser']].append(c)
    for p, cs in by_parser.items():
        if len(cs) > 1:
            hi, lo = max(cs, key=lambda c: c['recall@5']), min(cs, key=lambda c: c['recall@5'])
            if hi['recall@5'] - lo['recall@5'] >= 5:
                tips.append(f'同一个解析器 <b>{e(p)}</b>，只换分块方式就差 {hi["recall@5"] - lo["recall@5"]:.1f} 分'
                            f'（{e(lo["chunker"])} → {e(hi["chunker"])}）。先调分块，再考虑换解析器。')
    told = set()
    for c in combos:
        if c['parse_lost'] >= 10 and c['parser'] not in told:  # parsing loss is the same for every chunker
            told.add(c['parser'])
            tips.append(f'<b>{e(c["parser"])}</b> 有 {c["parse_lost"]}% 的题，证据在解析阶段就丢了，换分块和检索都救不回来。')
        if c['chunk_lost'] >= 10:
            tips.append(f'<b>{e(c["combo"])}</b> 有 {c["chunk_lost"]}% 的题，证据解析出来了但被分块切碎或打乱，试试更大的块或按结构切。')
    return tips + _route_tips(res) + _page_tips(res, lost)


CHECK_LABEL = {'ok': ('通过', '#2e7d32'), 'warn': ('注意', '#f9a825'), 'fail': ('不通过', '#c62828')}
TAG_LABEL = {'scanned': '扫描页', 'tall': '超长页', 'multi_column': '多栏', 'table': '表格', 'image_heavy': '图文混排'}


def _route_tips(res: dict) -> list[str]:
    routing = res.get('routing') or []
    if not routing:
        return []
    singles = [r for r in routing if r['name'].startswith('只用')]
    routed = next((r for r in routing if not r['name'].startswith('只用')), None)
    n_docs = len(res['docs'])
    tips = []
    bad = [r for r in singles if r['failed_docs']]
    if bad:
        tips.append('解析自检：' + '；'.join(f'只用 <b>{e(r["name"][3:])}</b> 有 {r["failed_docs"]} / {n_docs} 份文档不通过'
                                         for r in bad) + '。不通过 = 有整页丢失、扫描页没识别出文字，或者文本覆盖率太低，详见“解析自检与分流”。')
    if routed:
        best = max(singles, key=lambda r: (r['recall'] or 0, -r['failed_docs']))
        msg = (f'按规则分流 + 自检回退：每份文档按版面选解析器，自检不通过就换一个。结果 {routed["failed_docs"]} 份不通过'
               f'（单用最好的 {e(best["name"][3:])} 是 {best["failed_docs"]} 份）')
        if routed['recall'] is not None and best['recall'] is not None:
            msg += f'，Recall@5 {routed["recall"]}（单用 {e(best["name"][3:])} {best["recall"]}）'
        tips.append(msg + f'，解析共 {routed["seconds"]:.0f} 秒。文档多时用命令行 <code>ragprobe ingest</code> 批量这样处理。')
    elif singles and singles[0]['failed_docs']:
        tips.append('只选了一个解析器，自检不通过时没有备选。多勾一个解析器（例如 docling），报告会给出分流 + 回退的效果。')
    return tips


def _pages(ps: list[int]) -> str:
    return '、'.join(str(p + 1) for p in ps[:8]) + ('…' if len(ps) > 8 else '')


def _reasons_zh(c: dict) -> list[str]:
    r = []
    if c.get('error'):
        r.append('出错：' + c['error'][:80])
    if c.get('lost_pages'):
        r.append(f'第 {_pages(c["lost_pages"])} 页整页丢失')
    if c.get('no_ocr_pages'):
        r.append(f'扫描页 {_pages(c["no_ocr_pages"])} 没读出文字')
    if c.get('coverage') is not None and c['coverage'] < 0.8 and not c.get('lost_pages'):
        r.append('覆盖率过低')
    if c.get('ocr_pages'):
        r.append(f'{c["ocr_pages"]} 页 OCR 结果无法核对')
    return r


def _check_section(res: dict) -> list[str]:
    checks, routing = res.get('checks') or [], res.get('routing') or []
    if not checks:
        return []
    parsers = res['settings']['parsers']
    by = {(c['doc'], c['parser']): c for c in checks}
    routed = next((r for r in routing if not r['name'].startswith('只用')), None)
    out = ['<h2>解析自检与分流</h2><p class="muted">不出题也能做的检查：把每个解析器的输出和 PDF 文本层逐页对比，'
           '看有没有整页丢失、扫描页有没有识别出文字、文本覆盖率够不够。它不检查阅读顺序和表格结构。'
           '版面标签只读文本层，毫秒级，用来决定每份文档交给哪个解析器。</p>',
           '<table><tr><th>文档</th><th>版面</th>' + ''.join(f'<th>{e(p)}</th>' for p in parsers)
           + ('<th>分流结果</th>' if routed else '') + '</tr>']
    for d in res['docs']:
        tags = '、'.join(TAG_LABEL.get(t, t) for t in d.get('tags', [])) or '普通'
        cells = []
        for p in parsers:
            c = by.get((d['doc'], p))
            if not c:
                cells.append('<td>–</td>')
                continue
            label, color = CHECK_LABEL[c['status']]
            cov = f' {c["coverage"]:.0%}' if c['coverage'] is not None else ''
            why = f'<br><span class="muted">{e("；".join(_reasons_zh(c)))}</span>' if _reasons_zh(c) else ''
            cells.append(f'<td><b style="color:{color}">{label}</b><span class="muted">{cov}</span>{why}</td>')
        route = ''
        if routed:
            tried, final = routed['choice'][d['doc']]
            route = f'<td>{e(final)}' + (f'<br><span class="muted">{e(tried[0])} 不通过，已回退</span>' if len(tried) > 1 else '') + '</td>'
        out.append(f'<tr><td>{e(d["doc"])}<br><span class="muted">{d["pages"]} 页</span></td><td>{e(tags)}</td>{"".join(cells)}{route}</tr>')
    out.append('</table><p class="muted">百分比：PDF 文本层的文字有多少出现在解析结果里。扫描页没有文本层，只能看有没有读出文字，读得对不对无法核对。</p>')
    if routing:
        has_q = any(r['recall'] is not None for r in routing)
        out.append('<table><tr><th>方案</th>' + ('<th>Recall@5</th>' if has_q else '')
                   + '<th>自检不通过的文档</th><th>坏页</th><th>解析耗时</th><th>用到的解析器</th></tr>')
        for r in routing:
            used = '，'.join(f'{e(p)} {n} 份' for p, n in r['used'].items())
            out.append(f'<tr><td>{e(r["name"])}</td>' + (f'<td class="num">{r["recall"] if r["recall"] is not None else "–"}</td>' if has_q else '')
                       + f'<td class="num">{r["failed_docs"]}</td><td class="num">{r["bad_pages"]}</td>'
                       f'<td class="num">{r["seconds"]:.0f} 秒</td><td>{used}</td></tr>')
        rule = '默认 PyMuPDF4LLM，扫描件交给 Docling，自检不通过就回退到 Docling（规则来自 30 份文档的对比实验，只在选了这些解析器时生效）'
        chs = routing[0].get('chunkers')
        out.append('</table><p class="muted">坏页 = 最终输出里整页丢失的文本页 + 没识别出文字的扫描页。'
                   f'分流规则：{rule}。分流和回退的耗时按每个试过的解析器累加。'
                   + (f'Recall@5 用每个解析器分数最高的分块方式：{e("，".join(f"{p} {c}" for p, c in chs.items()))}。' if chs and has_q else '')
                   + '</p>')
    return out


def _page_tips(res: dict, lost: Counter) -> list[str]:
    tips = []
    for p, n in lost.items():
        tips.append(f'<b>{e(p)}</b> 有 {n} 页内容几乎全部丢失，而且没有报错，详见“页面体检”。')
    scanned = sum(d['scanned_pages'] for d in res['docs'])
    if scanned:
        tips.append(f'有 {scanned} 页是扫描件（没有文本层）。出题只用有文本层的页面，所以这些页的检索效果没有算进分数，'
                    f'只能看“页面体检”里各解析器有没有把它们读出来。')
    return tips


def render(res: dict, path: str) -> str:
    combos, docs = res['combos'], res['docs']
    qi = res.get('question_info', {})
    n_pages = sum(d['pages'] for d in docs)
    parts = [f'<!DOCTYPE html><html lang="zh"><head><meta charset="utf-8"><title>ragprobe 报告</title><style>{CSS}</style></head><body>',
             '<h1>ragprobe 报告：你的文档在 RAG 里掉分掉在哪</h1>',
             f'<p class="muted">{len(docs)} 份文档，{n_pages} 页，{len(res["questions"])} 道题'
             f'（来源：{e(qi.get("source"))}）。向量模型 {e(res["settings"]["embed_model"])}，取前 {res["settings"]["k"]} 个块。</p>']

    parts.append('<h2>结论</h2>' + ''.join(f'<div class="alert">{t}</div>' for t in _advice(res)))

    names = [c['combo'] for c in combos]
    if not combos:
        parts.append('<div class="ok">这次只做了页面体检，没有出题和打分。填入 API key 后再运行，就能看到各组合的检索对比。</div>')
        parts.extend(_check_section(res))
    else:
        # combos
        parts.append('<h2>各组合对比</h2>' + _legend())
        parts.append('<table><tr><th>解析器 | 分块</th><th>Recall@5</th><th>MRR@10</th><th>题目去向</th><th>解析丢失</th>'
                     '<th>分块后对不上</th><th>检索没排上</th><th>块数</th><th>每页秒数</th></tr>')
        top = max(c['recall@5'] for c in combos) if combos else 0
        for c in sorted(combos, key=lambda c: -c['recall@5']):
            cls = ' class="num best"' if c['recall@5'] == top else ' class="num"'
            parts.append(f'<tr><td>{e(c["combo"])}</td><td{cls}>{c["recall@5"]}</td><td class="num">{c["mrr@10"]}</td>'
                         f'<td>{_bar(c)}</td><td class="num">{c["parse_lost"]}%</td><td class="num">{c["chunk_lost"]}%</td>'
                         f'<td class="num">{c["retrieval_miss"]}%</td><td class="num">{c["n_chunks"]}</td>'
                         f'<td class="num">{c["sec_per_page"] if c["sec_per_page"] is not None else "–"}</td></tr>')
        parts.append('</table><p class="muted">题目去向：每道题按“解析 → 分块 → 检索”逐环检查，记在第一个失败的环节。'
                     '“分块后对不上”也包括块里的文字顺序被打乱、无法定位回原文的情况（常见于表格）。</p>')

        parts.extend(_check_section(res))

        # by doc
        parts.append('<h2>按文档：哪些是难文档</h2><p class="muted">各组合差距大的文档排在前面。'
                     '差距大说明这份文档上解析或分块的选择很关键；差距小的文档用哪个组合都行。</p>')
        rows = []
        for d in docs:
            vals = [res['by_doc'][n][d['doc']] for n in names]
            if not vals or vals[0]['n'] == 0:
                continue
            r5 = [v['recall@5'] for v in vals]
            rows.append((max(r5) - min(r5), d, vals))
        rows.sort(key=lambda x: -x[0])
        parts.append('<table><tr><th>文档</th><th>题数</th><th>页面</th>' + ''.join(f'<th>{e(n)}</th>' for n in names) + '<th>差距</th></tr>')
        for spread, d, vals in rows:
            flags = []
            if d['scanned_pages']:
                flags.append(f'{d["scanned_pages"]} 页扫描')
            if d['tall_pages']:
                flags.append(f'{d["tall_pages"]} 页超长')
            hi, lo = max(v['recall@5'] for v in vals), min(v['recall@5'] for v in vals)
            cells = ''.join(f'<td class="num{" best" if v["recall@5"] == hi and spread else ""}{" worst" if v["recall@5"] == lo and spread else ""}">{v["recall@5"]}</td>'
                            for v in vals)
            parts.append(f'<tr><td>{e(d["doc"])}</td><td class="num">{vals[0]["n"]}</td><td>{d["pages"]} 页 {e("，".join(flags))}</td>'
                         f'{cells}<td class="num">{spread:.0f}</td></tr>')
        parts.append('</table>')

        # by question type
        types = sorted({t for v in res['by_type'].values() for t in v})
        if len(types) > 1:
            parts.append('<h2>按题型</h2><table><tr><th>组合</th>' + ''.join(f'<th>{e(t)}</th>' for t in types) + '</tr>')
            for n in names:
                parts.append(f'<tr><td>{e(n)}</td>' + ''.join(
                    f'<td class="num">{res["by_type"][n].get(t, {}).get("recall@5", "–")}'
                    f' <span class="muted">({res["by_type"][n].get(t, {}).get("n", 0)})</span></td>' for t in types) + '</tr>')
            parts.append('</table>')

    # lost pages
    parts.append('<h2>页面体检：被静默丢掉的页</h2>')
    if res['lost_pages']:
        parts.append('<p class="muted">解析器对这些页几乎没有输出，也没有报错。参照是 PDF 自带的文本层；扫描页没有文本层，就拿读出最多文字的那个解析器当参照。</p>'
                     '<table><tr><th>文档</th><th>页</th><th>解析器</th><th>输出字数</th><th>应有字数（参照）</th></tr>')
        for x in sorted(res['lost_pages'], key=lambda x: (x['doc'], x['page'], x['parser'])):
            parts.append(f'<tr><td>{e(x["doc"])}</td><td class="num">{x["page"] + 1}</td><td>{e(x["parser"])}</td>'
                         f'<td class="num">{x["got"]}</td><td class="num">{x["expected"]}（{e(x["reference"])}）</td></tr>')
        parts.append('</table>')
    else:
        parts.append('<div class="ok">没有发现被整页丢掉的内容。</div>')

    if combos:
        # disagreements
        parts.append('<h2>失败样例：同一道题，各组合的结果不同</h2>')
        qs = {q['id']: q for q in res['questions']}
        pq = res['per_question']
        shown = 0
        for i, qid in enumerate(q['id'] for q in res['questions']):
            stages = {n: pq[n][i]['stage'] for n in names}
            if len(set(stages.values())) < 2:
                continue
            q = qs[qid]
            parts.append(f'<h3 style="font-size:15px">{e(q["question"])}</h3><p class="muted">{e(q["doc"])} 第 {q["page"] + 1} 页 · 答案：{e(q["answer"])}</p>'
                         f'<pre>{e(q["evidence"])}</pre><table><tr><th>组合</th><th>结果</th><th>排第一的块</th></tr>')
            for n in names:
                r = pq[n][i]
                top1 = r['top'][0][0] if r['top'] else None
                parts.append(f'<tr><td>{e(n)}</td><td style="color:{STAGE_COLOR[r["stage"]]}">{STAGE_LABEL[r["stage"]]}'
                             f'{f"（第 {r["rank"]} 名）" if r["rank"] else ""}</td>'
                             f'<td>{f"<pre>{e(top1[2])}</pre><span class=muted>{e(top1[0])} 第 {top1[1] + 1} 页</span>" if top1 else "–"}</td></tr>')
            parts.append('</table>')
            shown += 1
            if shown >= 15:
                break
        if not shown:
            parts.append('<div class="ok">所有组合在每道题上的结果都一样。</div>')

    # how
    rej = qi.get('rejected') or {}
    llm = qi.get('llm')
    parts.append('<h2>怎么算的</h2><ul class="muted">'
                 '<li>题目只从 PDF 自带的文本层出，不看任何解析器的输出，所以不会偏向某个解析器。每道题都带着证据在原文里的位置（页码、字符、坐标）。</li>'
                 '<li>“相关”按位置判断：把每个块放回 PDF 文本层，块的位置覆盖了证据位置的一半以上才算命中。只是字面相似、但出现在别处的模板文字不算。</li>'
                 '<li>局限：扫描页没有文本层，既不出题也无法按位置判断；表格的文字顺序在解析器输出和文本层里可能不同，会被记成“分块后对不上”。</li>'
                 + (f'<li>出题被过滤掉的：{e(", ".join(f"{k} {v}" for k, v in rej.items()))}。</li>' if rej else '')
                 + (f'<li>导入的题里有 {qi["unlocated"]} 道无法在文本层里定位，没有计入。</li>' if qi.get('unlocated') else '')
                 + (f'<li>LLM：{e(llm["model"])}，{llm["calls"]} 次调用，输入 {llm["prompt_tokens"]} tokens，输出 {llm["completion_tokens"]} tokens。</li>' if llm else '')
                 + '</ul></body></html>')
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(parts))
    return path
