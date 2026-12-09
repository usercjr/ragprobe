"""Chunkers. A spec string picks one:

  block:512           split on blank lines (Markdown blocks), pack blocks up to 512 chars
  block:512:squeeze   same, after removing table alignment padding
  fixed:512:64        fixed windows of 512 chars with 64 chars overlap (ignores structure)
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .textnorm import canon, squeeze


@dataclass
class Chunk:
    doc: str
    page: int        # page the chunk starts on (0-based)
    text: str


def _block(text: str, maxlen: int) -> list[str]:
    blocks = [b.strip() for b in re.split(r'\n\s*\n', text) if b.strip()]
    out, cur = [], ''
    for b in blocks:
        if len(b) > maxlen:
            if cur:
                out.append(cur); cur = ''
            out += [b[i:i + maxlen] for i in range(0, len(b), maxlen - 64)]
        elif len(cur) + len(b) + 2 > maxlen:
            out.append(cur); cur = b
        else:
            cur = f'{cur}\n\n{b}' if cur else b
    if cur:
        out.append(cur)
    return out


def _fixed(text: str, size: int, overlap: int) -> list[str]:
    step = max(1, size - overlap)
    return [text[i:i + size] for i in range(0, max(1, len(text) - overlap), step) if text[i:i + size].strip()]


def chunk_doc(doc: str, pages: list[str], spec: str) -> list[Chunk]:
    parts = spec.split(':')
    kind, size = parts[0], int(parts[1]) if len(parts) > 1 else 512
    do_squeeze = 'squeeze' in parts
    out = []
    for pi, page in enumerate(pages):
        t = canon(page)
        if do_squeeze:
            t = squeeze(t)
        if kind == 'block':
            pieces = _block(t, size)
        elif kind == 'fixed':
            ov = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 64
            pieces = _fixed(t, size, ov)
        else:
            raise ValueError(f'unknown chunker {spec!r}')
        out += [Chunk(doc, pi, p) for p in pieces]
    return out
