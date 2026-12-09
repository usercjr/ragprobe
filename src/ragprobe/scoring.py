"""Retrieve with each parser x chunker combination and say, for every question, where it was lost.

The funnel, per question:
  parse_lost      the evidence is not in the parser's output at all
  chunk_lost      it is in the output, but no single chunk covers it (split across chunks, or mangled
                  so that the chunk can no longer be placed in the document)
  retrieval_miss  some chunk covers it, but that chunk is not in the top k
  hit             a covering chunk is in the top k
Relevance is positional: a chunk covers the evidence when the chunk's place in the PDF text layer
overlaps at least half of one of the evidence's places.
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass

import numpy as np

from .chunking import Chunk
from .questions import Question
from .textlayer import TextLayer
from .textnorm import coverage, norm

K = 5
STAGES = ('hit', 'retrieval_miss', 'chunk_lost', 'parse_lost')


class Embedder:
    def __init__(self, model: str = 'BAAI/bge-small-zh-v1.5', cache_dir: str = '.ragprobe_cache/emb', device: str = 'cpu'):
        from sentence_transformers import SentenceTransformer
        self.name = model
        self.model = SentenceTransformer(model, device=device)
        self.model.max_seq_length = 512
        self.cache_dir = cache_dir
        # bge v1.5 models expect an instruction in front of short queries
        self.query_prefix = '为这个句子生成表示以用于检索相关文章：' if 'bge' in model and 'zh' in model else ''

    def encode(self, texts: list[str], is_query: bool = False) -> np.ndarray:
        if is_query and self.query_prefix:
            texts = [self.query_prefix + t for t in texts]
        key = hashlib.md5((self.name + '\x00' + '\x00'.join(texts)).encode('utf-8')).hexdigest()[:16]
        f = os.path.join(self.cache_dir, f'{key}.npy')
        if os.path.exists(f):
            return np.load(f)
        e = self.model.encode(texts, batch_size=32, normalize_embeddings=True, show_progress_bar=len(texts) > 200)
        os.makedirs(self.cache_dir, exist_ok=True)
        np.save(f, e)
        return e


@dataclass
class QResult:
    qid: str
    doc: str
    stage: str
    rank: int | None        # rank (1-based) of the first covering chunk within top 10, else None
    top: list               # [(chunk index, covers?)] for the top K


def _covers(regions: list[np.ndarray], cpos: np.ndarray) -> bool:
    if cpos is None or len(cpos) == 0:
        return False
    return any(len(r) and np.isin(r, cpos, assume_unique=True).sum() >= 0.5 * len(r) for r in regions)


def evaluate_combo(questions: list[Question], chunks: list[Chunk], layers: dict[str, TextLayer],
                   parsed_text: dict[str, str], embedder: Embedder, q_emb: np.ndarray) -> list[QResult]:
    """parsed_text: doc -> the parser's whole output for that doc (to tell parse loss from chunk loss)."""
    cnorm = [norm(c.text) for c in chunks]
    cpos = []
    for c, t in zip(chunks, cnorm):  # place every chunk in its document's text layer
        tl = layers.get(c.doc)
        regs = tl.locate(t, min_frac=0.2) if tl is not None else []
        cpos.append(np.sort(regs[0]) if regs else None)
    by_doc: dict[str, list[int]] = {}
    for i, c in enumerate(chunks):
        by_doc.setdefault(c.doc, []).append(i)
    c_emb = embedder.encode([c.text for c in chunks]) if chunks else np.zeros((0, q_emb.shape[1]))
    sims = q_emb @ c_emb.T if len(chunks) else np.zeros((len(questions), 0))
    doc_norm = {d: norm(t) for d, t in parsed_text.items()}

    out = []
    for qi, q in enumerate(questions):
        regions = [np.asarray(r) for r in q.regions]
        order = np.argsort(-sims[qi])[:10]
        top = [(int(ci), chunks[ci].doc == q.doc and _covers(regions, cpos[ci])) for ci in order]
        rank = next((i + 1 for i, (_, ok) in enumerate(top) if ok), None)
        if rank is not None and rank <= K:
            stage = 'hit'
        elif any(_covers(regions, cpos[ci]) for ci in by_doc.get(q.doc, [])):
            stage = 'retrieval_miss'
        elif coverage(norm(q.evidence), doc_norm.get(q.doc, '')) >= 0.5:
            stage = 'chunk_lost'
        else:
            stage = 'parse_lost'
        out.append(QResult(q.id, q.doc, stage, rank, top[:K]))
    return out


def summarize(results: list[QResult]) -> dict:
    n = max(1, len(results))
    s = {st: round(100 * sum(r.stage == st for r in results) / n, 1) for st in STAGES}
    s['recall@5'] = s['hit']
    s['mrr@10'] = round(sum(1 / r.rank for r in results if r.rank) / n, 3)
    s['n'] = len(results)
    return s
