"""Route each document to a parser, learn the routing rules from an evaluation, and replay them.

A policy is small enough to read and edit by hand:

  {"default": "pymupdf",
   "rules": [{"tag": "scanned", "parser": "docling", "why": "..."}],
   "fallback": ["docling"]}

For a document, the first rule whose tag it carries picks the parser, otherwise the default; the
fallback parsers are tried in order when the check (check.py) fails. Tags come from the PDF text
layer only, so tagging a document costs milliseconds and needs no parser and no LLM.

`learn` derives a policy from a ragprobe evaluation (results.json + its cached parses): per tag, the
parser that fails the check least, then retrieves best, then parses fastest. `replay` re-runs the
documents of that evaluation through any strategy using the cached parses, so a policy is judged on
recall, parse time and documents that still fail the check, next to every single parser.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

from .check import Check, better, check_parse
from .textlayer import TextLayer

# most specific first: a scanned document that also has tables is routed as scanned
TAGS = ('scanned', 'tall', 'multi_column', 'table', 'image_heavy')
TAG_LABEL = {'scanned': '扫描页', 'tall': '超长页', 'multi_column': '多栏', 'table': '表格', 'image_heavy': '图文混排'}

TABLE_RULES = 8         # a page with at least this many ruling lines counts as having a table
MULTI_COL_SHARE = 0.3   # share of text pages laid out in columns for the document to count as multi-column

DEFAULT_POLICY = {  # what `ragprobe learn` derived from the 30-document bake-off (see README)
    'default': 'pymupdf',
    'rules': [{'tag': 'scanned', 'parser': 'docling', 'why': 'PyMuPDF4LLM does no OCR; scanned pages come back empty'}],
    'fallback': ['docling'],
    'source': 'built-in, learned from the 30-document bake-off',
}


def _multi_column(tl: TextLayer, page) -> bool:
    w = page.width
    left = right = 0
    for b in tl.blocks:
        if b.page != page.no:
            continue
        n = b.end - b.start
        x0, x1 = b.bbox[0], b.bbox[2]
        if x1 - x0 > 0.55 * w:
            continue
        if x1 <= 0.55 * w:
            left += n
        elif x0 >= 0.45 * w:
            right += n
    return page.n_chars > 0 and left >= 0.25 * page.n_chars and right >= 0.25 * page.n_chars


def doc_tags(tl: TextLayer) -> list[str]:
    """Layout tags for one document, from its text layer only."""
    pages = tl.pages
    text_pages = [p for p in pages if p.kind in ('text', 'mixed') and p.n_chars >= 200]
    tags = set()
    if any(p.kind == 'scanned' for p in pages):
        tags.add('scanned')
    if any(p.very_tall for p in pages):
        tags.add('tall')
    if text_pages and sum(_multi_column(tl, p) for p in text_pages) >= MULTI_COL_SHARE * len(text_pages):
        tags.add('multi_column')
    if any(p.n_rules >= TABLE_RULES for p in pages):
        tags.add('table')
    if any(p.kind == 'mixed' for p in pages):
        tags.add('image_heavy')
    return [t for t in TAGS if t in tags]


def attempts(policy: dict, tags: list[str], available: list[str] | None = None) -> list[str]:
    """Parsers to try for a document, in order."""
    first = next((r['parser'] for t in TAGS if t in tags for r in policy.get('rules', []) if r['tag'] == t),
                 policy['default'])
    order = []
    for p in [first, *policy.get('fallback', [])]:
        if p not in order and (available is None or p in available):
            order.append(p)
    if available:  # the policy's parsers are not installed: use what is, in the given order
        order += [p for p in available if p not in order][:max(0, 1 - len(order))]
    return order


def load_policy(path: str | None) -> dict:
    return json.load(open(path, encoding='utf-8')) if path else DEFAULT_POLICY


# ---------------------------------------------------------------- learning from an evaluation

@dataclass
class DocData:
    doc: str
    tags: list[str]
    pages: int
    checks: dict = field(default_factory=dict)     # parser -> Check
    hits: dict = field(default_factory=dict)       # parser -> questions hit (top 5)
    n_q: int = 0


def load_eval(out_dir: str, pdf_dir: str, chunker: str | None = None) -> tuple[list[DocData], list[str], dict]:
    """Documents of a finished `ragprobe run`, with tags, checks and per-parser hits.

    chunker: one chunker spec for every parser, or None to pair each parser with the chunker that
    scored best for it overall (e.g. Docling with squeeze, PyMuPDF4LLM without), as one would deploy it.
    Returns (docs, parsers, {parser: chunker})."""
    res = json.load(open(os.path.join(out_dir, 'results.json'), encoding='utf-8'))
    parsers = res['settings']['parsers']
    if chunker:
        pick = {p: chunker for p in parsers}
    else:
        pick = {p: max((c for c in res['combos'] if c['parser'] == p), key=lambda c: c['recall@5'])['chunker']
                for p in parsers}
    qdoc = {q['id']: q['doc'] for q in res['questions']}
    docs = []
    for prof in res['docs']:
        d = prof['doc']
        tl = TextLayer.from_pdf(os.path.join(pdf_dir, d + '.pdf'), d)
        dd = DocData(d, doc_tags(tl), len(tl.pages))
        for p in parsers:
            parsed = json.load(open(os.path.join(out_dir, 'parsed', p, d + '.json'), encoding='utf-8'))
            dd.checks[p] = check_parse(tl, parsed, p)
            rows = [r for r in res['per_question'].get(f'{p} | {pick[p]}', []) if qdoc.get(r['qid']) == d]
            dd.hits[p] = sum(r['stage'] == 'hit' for r in rows)
            dd.n_q = len(rows)
        docs.append(dd)
    return docs, parsers, pick


def _secs(d: DocData, p: str) -> float:
    return d.checks[p].seconds or 0.0


def _pick(docs: list[DocData], parsers: list[str], fallback: str, margin: float, min_q: int) -> tuple[str, str]:
    """The parser for a group of documents, and why. Each candidate is judged as it would run:
    that parser first, the fallback when its check fails, with the time of both."""
    runs = {p: replay(p, docs, lambda d, p=p: [p, fallback], True) for p in parsers}
    least = min(o.failed_docs for o in runs.values())
    cand = [p for p in parsers if runs[p].failed_docs == least]
    n_q = sum(d.n_q for d in docs)
    if n_q >= min_q:
        best = max(runs[p].recall for p in cand)
        near = [p for p in cand if runs[p].recall >= best - margin]
        p = min(near, key=lambda p: runs[p].seconds)
        why = f'recall@5 {runs[p].recall:.0f} on {n_q} questions'
        if len(near) > 1:
            why += f'; fastest within {margin:g} points of the best ({best:.0f})'
    else:
        p = min(cand, key=lambda p: runs[p].seconds)
        why = f'too few questions ({n_q}); fastest'
    if runs[p].fallbacks:
        why += f'; falls back on {runs[p].fallbacks} of {len(docs)} docs'
    return p, why


def learn(docs: list[DocData], parsers: list[str], margin: float = 3.0, min_q: int = 8) -> dict:
    # fallback: the parser that fails the check least over everything (ties: more hits, then faster)
    fallback = min(parsers, key=lambda p: (sum(d.checks[p].status == 'fail' for d in docs),
                                           -sum(d.hits[p] for d in docs), sum(_secs(d, p) for d in docs)))
    plain = [d for d in docs if not d.tags] or docs
    default, why = _pick(plain, parsers, fallback, margin, min_q)
    rules = []
    for t in TAGS:
        group = [d for d in docs if t in d.tags]
        if not group:
            continue
        p, w = _pick(group, parsers, fallback, margin, min_q)
        if p != default:
            rules.append({'tag': t, 'parser': p, 'why': f'{len(group)} docs; {w}'})
    return {'default': default, 'default_why': why, 'rules': rules,
            'fallback': [fallback] if fallback != default else [],
            'source': f'learned from {len(docs)} documents'}


# ---------------------------------------------------------------- replay

@dataclass
class Outcome:
    name: str
    hits: int = 0
    n_q: int = 0
    seconds: float = 0.0
    failed_docs: int = 0
    bad_pages: int = 0          # lost text pages + scanned pages without text, in the final output
    used: dict = field(default_factory=dict)
    fallbacks: int = 0
    choice: dict = field(default_factory=dict)   # doc -> (parsers tried in order, parser kept)

    @property
    def recall(self) -> float:
        return round(100 * self.hits / max(1, self.n_q), 1)


def replay(name: str, docs: list[DocData], choose, use_check: bool) -> Outcome:
    """choose(doc) -> ordered parsers. With use_check, move on to the next parser while the check fails;
    every parser tried costs its parse time."""
    o = Outcome(name)
    for d in docs:
        order = choose(d)
        tried, final = [], None
        for p in order if use_check else order[:1]:
            tried.append(p)
            if final is None or better(d.checks[p], d.checks[final]) is d.checks[p]:
                final = p
            if d.checks[p].status != 'fail':
                break
        c: Check = d.checks[final]
        o.hits += d.hits[final]
        o.n_q += d.n_q
        o.seconds += sum(_secs(d, p) for p in tried)
        o.failed_docs += c.status == 'fail'
        o.bad_pages += len(c.lost_pages) + len(c.no_ocr_pages)
        o.used[final] = o.used.get(final, 0) + 1
        o.fallbacks += len(tried) > 1
        o.choice[d.doc] = (tried, final)
    return o


def summary(docs: list[DocData], parsers: list[str], policy: dict = DEFAULT_POLICY) -> list[dict]:
    """Each selected parser on its own, and (with 2+ parsers) the policy with check and fallback, as rows
    for the report. Recall is over the documents' questions (0 questions: only the check columns mean anything)."""
    outs = [replay(f'只用 {p}', docs, lambda d, p=p: [p], False) for p in parsers]
    if len(parsers) > 1:
        outs.append(replay('按规则分流 + 自检回退', docs, lambda d: attempts(policy, d.tags, parsers), True))
    return [{'name': o.name, 'recall': o.recall if o.n_q else None, 'n_q': o.n_q, 'seconds': round(o.seconds, 1),
             'failed_docs': o.failed_docs, 'bad_pages': o.bad_pages, 'fallbacks': o.fallbacks, 'used': o.used,
             'choice': o.choice} for o in outs]


def compare(docs: list[DocData], parsers: list[str], policy: dict, margin: float = 3.0) -> list[Outcome]:
    """Every single parser, the policy with and without the check, the policy learned leave-one-out,
    and the per-document oracle."""
    out = [replay(f'only {p}', docs, lambda d, p=p: [p], False) for p in parsers]
    out.append(replay('route (no check)', docs, lambda d: attempts(policy, d.tags, parsers), False))
    out.append(replay('route + check', docs, lambda d: attempts(policy, d.tags, parsers), True))

    def loo(d):  # learn on every other document, route this one
        pol = learn([x for x in docs if x.doc != d.doc], parsers, margin)
        return attempts(pol, d.tags, parsers)
    out.append(replay('route + check, leave-one-out', docs, loo, True))
    out.append(replay('oracle (best per doc, not achievable)', docs,
                      lambda d: [max(parsers, key=lambda p: (d.checks[p].status != 'fail', d.hits[p], -_secs(d, p)))],
                      False))
    return out
