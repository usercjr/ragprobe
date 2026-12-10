"""End-to-end run: parse -> check pages -> questions -> retrieve and score -> results.json (+ report)."""
from __future__ import annotations

import glob
import json
import os
import time
from collections import defaultdict
from dataclasses import asdict

from . import parsers as P
from . import questions as Q
from .check import check_parse
from .chunking import chunk_doc
from .diagnose import doc_profile, find_lost_pages
from .routing import DocData, doc_tags
from .routing import summary as route_summary
from .scoring import STAGES, Embedder, evaluate_combo, summarize
from .textlayer import TextLayer


def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)


def run(pdf_dir: str, out: str, parsers: list[str], chunkers: list[str], n_questions: int = 12,
        embed_model: str = 'BAAI/bge-small-zh-v1.5', questions_file: str | None = None, llm=None,
        on_log=None, diagnose_only: bool = False) -> dict:
    """on_log(message) receives progress messages (default: print with a timestamp)."""
    say = on_log or log
    pdfs = sorted(glob.glob(os.path.join(pdf_dir, '*.pdf')))
    if not pdfs:
        raise SystemExit(f'no PDFs in {pdf_dir}')
    os.makedirs(out, exist_ok=True)
    docs = {os.path.splitext(os.path.basename(p))[0]: p for p in pdfs}
    say(f'{len(docs)} PDFs; parsers={parsers}; chunkers={chunkers}')

    layers = {d: TextLayer.from_pdf(p, d) for d, p in docs.items()}

    # 1. parse (cached per parser/doc)
    parsed = defaultdict(dict)
    for parser in parsers:
        t0 = time.time()
        for i, (d, p) in enumerate(docs.items()):
            say(f'  {parser}: parsing {d} ({i + 1}/{len(docs)})')
            parsed[parser][d] = P.parse(parser, p, os.path.join(out, 'parsed', parser, f'{d}.json'))
            if parsed[parser][d].get('error'):
                say(f'  {parser} failed on {d}: {parsed[parser][d]["error"][:200]}')
        say(f'parsed with {parser} ({time.time() - t0:.0f}s)')

    # 2. question-free checks: lost pages, layout tags, a check of every parse, routing without questions
    lost = [asdict(x) for d, tl in layers.items() for x in find_lost_pages(tl, {p: parsed[p][d] for p in parsers})]
    profiles = [doc_profile(tl) | {'tags': doc_tags(tl)} for tl in layers.values()]
    checks = {d: {p: check_parse(tl, parsed[p][d], p) for p in parsers} for d, tl in layers.items()}
    check_rows = [{'doc': d, 'parser': p, 'status': c.status, 'coverage': c.coverage, 'lost_pages': c.lost_pages,
                   'no_ocr_pages': c.no_ocr_pages, 'ocr_pages': c.ocr_pages, 'error': c.error, 'reasons': c.reasons,
                   'seconds': c.seconds} for d, cs in checks.items() for p, c in cs.items()]
    route_docs = [DocData(pr['doc'], pr['tags'], pr['pages'], checks[pr['doc']], {p: 0 for p in parsers}, 0)
                  for pr in profiles]
    settings = {'parsers': parsers, 'chunkers': chunkers, 'embed_model': embed_model, 'k': 5,
                'pdf_dir': os.path.abspath(pdf_dir)}
    empty = {'docs': profiles, 'lost_pages': lost, 'checks': check_rows, 'routing': route_summary(route_docs, parsers),
             'questions': [], 'combos': [], 'by_doc': {}, 'by_type': {}, 'per_question': {}, 'settings': settings}
    n_fail = sum(r['status'] == 'fail' for r in check_rows)
    say(f'parse check: {n_fail} of {len(check_rows)} parses failed')
    if diagnose_only:
        say('page check only (no questions)')
        empty['question_info'] = {'source': None}
        json.dump(empty, open(os.path.join(out, 'results.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        return empty

    # 3. questions
    qs, q_info = [], {'source': None, 'rejected': {}, 'unlocated': 0}
    if questions_file:
        recs = defaultdict(list)
        for line in open(questions_file, encoding='utf-8'):
            r = json.loads(line)
            recs[os.path.splitext(os.path.basename(r['doc']))[0]].append(r)
        for d, tl in layers.items():
            got, missed = Q.from_records(tl, recs.get(d, []))
            qs += got; q_info['unlocated'] += missed
        q_info['source'] = os.path.basename(questions_file)
    else:
        q_info['source'] = 'llm'
        for d, tl in layers.items():
            f = os.path.join(out, 'questions', f'{d}.jsonl')
            if os.path.exists(f):
                qs += Q.load(f); continue
            if llm is None:
                raise SystemExit('need an LLM (set RAGPROBE_LLM_API_KEY / DEEPSEEK_API_KEY) or --questions FILE')
            got, rej = Q.generate(tl, llm, n_questions)
            Q.save(got, f); qs += got
            for k, v in rej.items():
                q_info['rejected'][k] = q_info['rejected'].get(k, 0) + v
            say(f'  questions for {d}: {len(got)} kept, rejected {rej or "none"}')
        if llm is not None:
            q_info['llm'] = {'model': llm.model, **llm.usage}
    say(f'{len(qs)} questions')
    if not qs:  # e.g. only scanned pages: nothing to score, keep the page check
        empty['question_info'] = q_info
        json.dump(empty, open(os.path.join(out, 'results.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        return empty

    # 4. retrieve and score every combination
    emb = Embedder(embed_model, cache_dir=os.path.join(out, '.cache', 'emb'))
    q_emb = emb.encode([q.question for q in qs], is_query=True)
    combos, per_q = [], {}
    for parser in parsers:
        secs = [v['seconds'] for v in parsed[parser].values() if v.get('seconds')]
        n_pages = sum(len(tl.pages) for tl in layers.values())
        for ch in chunkers:
            chunks = [c for d in docs for c in chunk_doc(d, parsed[parser][d].get('pages') or [], ch)]
            res = evaluate_combo(qs, chunks, layers, {d: ''.join(parsed[parser][d].get('pages') or []) for d in docs},
                                 emb, q_emb)
            name = f'{parser} | {ch}'
            per_q[name] = res
            combos.append({'combo': name, 'parser': parser, 'chunker': ch, 'n_chunks': len(chunks),
                           'sec_per_page': round(sum(secs) / n_pages, 2) if secs else None, **summarize(res)})
            say(f'  {name}: R@5={combos[-1]["recall@5"]} {", ".join(f"{s}={combos[-1][s]}" for s in STAGES[1:])}')
            chunk_store = {i: (c.doc, c.page, c.text[:400]) for i, c in enumerate(chunks)}
            for r in res:  # keep only what the report shows
                r.top = [(chunk_store[ci], ok) for ci, ok in r.top[:1]]

    # 5. breakdowns
    by_doc = {name: {d: summarize([r for r in res if r.doc == d]) for d in docs} for name, res in per_q.items()}
    qtype = {q.id: q.type for q in qs}
    by_type = {name: {t: summarize([r for r in res if qtype[r.qid] == t]) for t in sorted(set(qtype.values()))}
               for name, res in per_q.items()}
    # 6. routing with questions: each parser judged with its best chunker, as it would be deployed
    best_ch = {p: max((c for c in combos if c['parser'] == p), key=lambda c: c['recall@5'])['chunker'] for p in parsers}
    for rd in route_docs:
        for p in parsers:
            rows = [r for r in per_q[f'{p} | {best_ch[p]}'] if r.doc == rd.doc]
            rd.hits[p] = sum(r.stage == 'hit' for r in rows)
            rd.n_q = len(rows)
    routing = route_summary(route_docs, parsers)
    for row in routing:
        row['chunkers'] = best_ch

    result = {
        'docs': profiles, 'lost_pages': lost, 'checks': check_rows, 'routing': routing,
        'questions': [asdict(q) | {'regions': None} for q in qs],
        'question_info': q_info, 'combos': combos, 'by_doc': by_doc, 'by_type': by_type,
        'per_question': {name: [asdict(r) for r in res] for name, res in per_q.items()},
        'settings': settings,
    }
    json.dump(result, open(os.path.join(out, 'results.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    return result
