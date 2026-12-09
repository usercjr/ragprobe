"""Generate evaluation questions from the PDF's own text layer, never from a parser's output.

Questions written from parser A's Markdown would be easiest for parser A. Here the LLM only sees text-layer
blocks, and must quote its evidence verbatim; the quote is then located in the text layer, so every
question carries a region (page + characters + bbox) that no parser had a hand in.
"""
from __future__ import annotations

import json
import math
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass

from .textlayer import TextLayer
from .textnorm import cjk_ratio, coverage, norm

SYSTEM_ZH = """你是 RAG 检索评测的出题人。根据给出的文档片段出题，用来测试检索系统能否找到正确的片段。
要求：
1. 每道题只能依据其中一个编号块回答，答案必须能在那个块里找到。
2. 问题要能脱离文档单独看懂：写出具体的名称（公司、标准号、条款、表格名、人名等），不要写“本文”“上表”“该公司”这类离开文档就不知所指的说法。
3. 题型尽量多样：数字或日期、表格中的某个单元格、定义或结论、列举。不要出凭常识就能回答的题（例如课本常识），问题里也不能直接出现答案。
4. evidence 必须从块里原样复制一段连续文字（20 到 150 字），且包含答案。不要改写、不要加省略号。
5. answer 尽量短（一个数、一个名称或一句话）。
只输出 JSON：{"questions": [{"block": 块编号, "question": "...", "answer": "...", "evidence": "...", "type": "number|table|fact|list"}]}"""

SYSTEM_EN = """You write evaluation questions for a RAG retrieval test, based on the given document blocks.
Rules:
1. Each question must be answerable from exactly one numbered block.
2. Questions must make sense on their own: name the specific entity (company, standard, section, table, person); never "this document", "the table above", "the company".
3. Mix types: numbers/dates, a cell in a table, a definition or conclusion, a list. No questions answerable from general knowledge, and never put the answer in the question.
4. "evidence" must be copied verbatim from the block: one contiguous span of 10-60 words that contains the answer. No paraphrase, no ellipsis.
5. Keep "answer" short.
Output JSON only: {"questions": [{"block": n, "question": "...", "answer": "...", "evidence": "...", "type": "number|table|fact|list"}]}"""


@dataclass
class Question:
    id: str
    doc: str
    page: int
    question: str
    answer: str
    evidence: str
    type: str
    regions: list          # list of lists of stream positions (one per place the evidence occurs)
    bbox: list             # [(page, (x0, y0, x1, y1))] of the first region, for display


def _title(tl: TextLayer) -> str:
    for b in tl.blocks[:5]:
        line = b.text.strip().split('\n')[0].strip()
        if len(line) >= 4:
            return line[:80]
    return tl.doc


def _pick_pages(tl: TextLayer, n_pages: int) -> list[int]:
    ok = [p.no for p in tl.pages if p.kind in ('text', 'mixed') and p.n_chars >= 100]
    if len(ok) <= n_pages:
        return ok
    step = len(ok) / n_pages
    return [ok[int(i * step)] for i in range(n_pages)]


def _page_prompt(tl: TextLayer, page: int, title: str, per_page: int, max_chars: int = 2500):
    blocks = [b for b in tl.blocks if b.page == page and b.end - b.start >= 15]
    shown, used = [], 0
    for b in blocks:
        t = b.text.strip()[:600]
        if used + len(t) > max_chars and shown:
            break
        shown.append((len(shown) + 1, b, t)); used += len(t)
    body = '\n\n'.join(f'[{i}]\n{t}' for i, _, t in shown)
    zh = cjk_ratio(tl.stream) > 0.2
    user = (f'文档标题：{title}\n第 {page + 1} 页的文本块：\n\n{body}\n\n请出 {per_page} 道题。' if zh else
            f'Document title: {title}\nText blocks from page {page + 1}:\n\n{body}\n\nWrite {per_page} questions.')
    return (SYSTEM_ZH if zh else SYSTEM_EN), user, {i: b for i, b, _ in shown}


def _validate(tl: TextLayer, item: dict, blocks: dict, page: int):
    try:
        b = blocks[int(item['block'])]
        q, a, ev = str(item['question']).strip(), str(item['answer']).strip(), str(item['evidence']).strip()
    except (KeyError, ValueError, TypeError):
        return None, 'malformed'
    ev_n, a_n = norm(ev), norm(a)
    if len(ev_n) < 8 or not a_n or len(q) < 6:
        return None, 'too short'
    block_n = tl.stream[b.start:b.end]
    if coverage(ev_n, block_n) < 0.9:
        return None, 'evidence not verbatim'
    if coverage(a_n, ev_n) < 0.6 and a_n not in ev_n:
        return None, 'answer not in evidence'
    if len(a_n) >= 2 and a_n in norm(q):
        return None, 'answer given away in question'
    regions = tl.locate(ev_n, min_frac=0.6, max_regions=3)
    if not regions or int(tl.page_of[regions[0][0]]) != page:
        return None, 'evidence not located'
    return (q, a, ev, str(item.get('type', 'fact')), [r.tolist() for r in regions],
            tl.page_bbox(regions[0])), None


def generate(tl: TextLayer, llm, n_questions: int = 12, per_page: int = 3, workers: int = 4) -> tuple[list[Question], dict]:
    """Ask the LLM for questions page by page; keep only those whose evidence is found in the text layer.
    Documents with few usable pages get more questions per page (up to 8), so short documents are not
    under-sampled."""
    title = _title(tl)
    pages = _pick_pages(tl, math.ceil(n_questions / per_page))
    if pages:
        per_page = min(8, max(per_page, math.ceil(n_questions / len(pages))))
    rejected: dict[str, int] = {}

    def one(page):
        system, user, blocks = _page_prompt(tl, page, title, per_page)
        if not blocks:
            return []
        try:
            items = llm.json(system, user).get('questions', [])
        except RuntimeError:
            rejected['llm error'] = rejected.get('llm error', 0) + 1
            return []
        out = []
        for it in items if isinstance(items, list) else []:
            ok, why = _validate(tl, it, blocks, page)
            if ok:
                out.append((page, *ok))
            else:
                rejected[why] = rejected.get(why, 0) + 1
        return out

    with ThreadPoolExecutor(workers) as ex:
        results = [r for rs in ex.map(one, pages) for r in rs]
    seen, qs = set(), []
    for page, q, a, ev, typ, regions, bbox in results:
        key = norm(q)
        if key in seen:
            continue
        seen.add(key)
        qs.append(Question(f'{tl.doc}#{len(qs)}', tl.doc, page, q, a, ev, typ, regions, bbox))
    return qs[:n_questions], rejected


def from_records(tl: TextLayer, records: list[dict]) -> tuple[list[Question], int]:
    """Import existing QA pairs ({"question", "answer", "evidence"}) for one document.
    Evidence may be a string or a list of snippets; each is located in the text layer.
    Returns the questions that could be located and the number that could not."""
    qs, missed = [], 0
    for r in records:
        parts = r['evidence'] if isinstance(r['evidence'], list) else [r['evidence']]
        regions = []
        for part in parts:
            regions += tl.locate(norm(str(part)), min_frac=0.3, max_regions=3)
        if not regions:
            missed += 1
            continue
        ev = '\n'.join(map(str, parts))
        qs.append(Question(f'{tl.doc}#{len(qs)}', tl.doc, int(tl.page_of[regions[0][0]]), str(r['question']),
                           str(r.get('answer', '')), ev, str(r.get('type', 'imported')),
                           [x.tolist() for x in regions], tl.page_bbox(regions[0])))
    return qs, missed


def save(qs: list[Question], path: str):
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        for q in qs:
            f.write(json.dumps(asdict(q), ensure_ascii=False) + '\n')


def load(path: str) -> list[Question]:
    return [Question(**json.loads(l)) for l in open(path, encoding='utf-8')]
