"""Parse a folder of PDFs for a RAG index: route each document, check the result, fall back if needed.

For every document: tag it from its text layer -> pick a parser with the policy -> parse -> check the
output against the text layer -> if the check fails, try the policy's fallback parsers. The best output
is written to OUT/docs/<doc>.json ({"doc", "parser", "pages": [markdown per page]}) and one line per
document goes to OUT/manifest.jsonl, so a later step (chunking, embedding) reads clean, checked input
and a human can review the documents that still failed.
"""
from __future__ import annotations

import glob
import json
import os
import time

from . import parsers as P
from .check import better, check_parse
from .routing import attempts, doc_tags
from .textlayer import TextLayer


def ingest(pdf_dir: str, out: str, policy: dict, available: list[str] | None = None, on_log=print) -> list[dict]:
    pdfs = sorted(glob.glob(os.path.join(pdf_dir, '*.pdf')))
    if not pdfs:
        raise SystemExit(f'no PDFs in {pdf_dir}')
    available = available or list(P.PARSERS)
    os.makedirs(os.path.join(out, 'docs'), exist_ok=True)
    rows = []
    t_all = time.time()
    for i, pdf in enumerate(pdfs):
        doc = os.path.splitext(os.path.basename(pdf))[0]
        t0 = time.time()
        tl = TextLayer.from_pdf(pdf, doc)
        tags = doc_tags(tl)
        plan = attempts(policy, tags, available)
        best, best_parsed, tried = None, None, []
        for p in plan:
            parsed = P.parse(p, pdf, os.path.join(out, 'parsed', p, f'{doc}.json'))
            chk = check_parse(tl, parsed, p)
            tried.append({'parser': p, 'status': chk.status, 'coverage': chk.coverage, 'reasons': chk.reasons,
                          'seconds': chk.seconds})
            if best is None or better(chk, best) is chk:
                best, best_parsed = chk, parsed
            if chk.status != 'fail':
                break
        json.dump({'doc': doc, 'parser': best.parser, 'pages': best_parsed.get('pages') or []},
                  open(os.path.join(out, 'docs', f'{doc}.json'), 'w', encoding='utf-8'), ensure_ascii=False)
        row = {'doc': doc, 'pages': len(tl.pages), 'tags': tags, 'parser': best.parser, 'status': best.status,
               'reasons': best.reasons, 'attempts': tried, 'seconds': round(time.time() - t0, 1)}
        rows.append(row)
        note = f' (after {", ".join(a["parser"] for a in tried[:-1])} failed)' if len(tried) > 1 else ''
        on_log(f'[{i + 1}/{len(pdfs)}] {doc}: tags={",".join(tags) or "-"} -> {best.parser}{note}: {best.status}'
               + (f' — {"; ".join(best.reasons)}' if best.reasons else ''))
    with open(os.path.join(out, 'manifest.jsonl'), 'w', encoding='utf-8') as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')
    n = len(rows)
    by = {}
    for r in rows:
        by[r['parser']] = by.get(r['parser'], 0) + 1
    fails = [r['doc'] for r in rows if r['status'] == 'fail']
    on_log(f'{n} docs in {time.time() - t_all:.0f}s; parsers used {by}; '
           f'{sum(len(r["attempts"]) > 1 for r in rows)} fell back; {len(fails)} still failing'
           + (f': {fails[:10]}' if fails else ''))
    return rows
