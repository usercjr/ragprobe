"""The PDF's own text layer as a parser-independent coordinate system.

Every character of the text layer gets a position in one normalised stream, together with its page
and bounding box. Evidence and chunks are both located in this stream, so "is this chunk relevant?"
becomes "do the two regions overlap?", which does not depend on how any parser formatted its output.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

import fitz
import numpy as np

fitz.TOOLS.mupdf_display_errors(False)  # malformed content streams are common; don't spam stderr

G = 4  # n-gram size used to locate text in the stream
_KEEP = re.compile(r'\w')


@dataclass
class Page:
    no: int                 # 0-based
    width: float
    height: float
    n_chars: int            # normalised text-layer characters on this page
    image_ratio: float      # share of the page area covered by images
    n_rules: int = 0        # straight horizontal/vertical vector lines (table borders, underlines)

    @property
    def kind(self) -> str:
        if self.n_chars < 20 and self.image_ratio > 0.5:
            return 'scanned'
        if self.n_chars < 20:
            return 'empty'
        if self.image_ratio > 0.5:
            return 'mixed'
        return 'text'

    @property
    def very_tall(self) -> bool:
        return self.height > 3 * self.width


def _count_rules(pg, max_paths: int = 5000) -> int:
    """Horizontal/vertical vector lines longer than 10pt: a cheap signal for ruled tables."""
    try:
        drawings = pg.get_drawings()
    except Exception:
        return 0
    n = 0
    for d in drawings[:max_paths]:
        for it in d.get('items', ()):
            if it[0] == 'l':
                a, b = it[1], it[2]
                if (abs(a.y - b.y) < 1 and abs(a.x - b.x) > 10) or (abs(a.x - b.x) < 1 and abs(a.y - b.y) > 10):
                    n += 1
            elif it[0] == 're':
                r = it[1]
                if min(r.width, r.height) < 2 and max(r.width, r.height) > 10:
                    n += 1
    return n


@dataclass
class Block:
    page: int
    bbox: tuple
    text: str               # raw text, lines joined with newlines
    start: int              # span in the normalised stream
    end: int


@dataclass
class TextLayer:
    doc: str
    stream: str
    page_of: np.ndarray     # (n,) page per stream position
    boxes: np.ndarray       # (n, 4) bbox per stream position
    pages: list[Page]
    blocks: list[Block]
    index: dict = field(default_factory=dict, repr=False)

    @classmethod
    def from_pdf(cls, path: str, doc_id: str) -> 'TextLayer':
        chars, page_of, boxes, pages, blocks = [], [], [], [], []
        with fitz.open(path) as pdf:
            for pno, pg in enumerate(pdf):
                start_page = len(chars)
                for b in pg.get_text('rawdict')['blocks']:
                    if b.get('type') != 0:
                        continue
                    b_start, lines = len(chars), []
                    for line in b['lines']:
                        raw = []
                        for sp in line['spans']:
                            for c in sp['chars']:
                                raw.append(c['c'])
                                for ch in unicodedata.normalize('NFKC', c['c']):
                                    if _KEEP.match(ch) and ch != '_':
                                        chars.append(ch.lower()); page_of.append(pno); boxes.append(c['bbox'])
                        lines.append(''.join(raw))
                    if len(chars) > b_start:
                        blocks.append(Block(pno, tuple(b['bbox']), '\n'.join(lines), b_start, len(chars)))
                area = max(1.0, pg.rect.width * pg.rect.height)
                img = 0.0
                for info in pg.get_image_info():
                    r = fitz.Rect(info['bbox']) & pg.rect
                    img += max(0.0, r.width) * max(0.0, r.height)
                pages.append(Page(pno, pg.rect.width, pg.rect.height, len(chars) - start_page, min(1.0, img / area),
                                  _count_rules(pg)))
        tl = cls(doc_id, ''.join(chars), np.array(page_of, np.int32),
                 np.array(boxes, np.float32).reshape(-1, 4), pages, blocks)
        tl._build_index()
        return tl

    def _build_index(self):
        ix: dict[str, list[int]] = {}
        s = self.stream
        for i in range(len(s) - G + 1):
            ix.setdefault(s[i:i + G], []).append(i)
        self.index = ix

    # ---------- locating text ----------
    def _hits(self, text_n: str) -> tuple[np.ndarray, int]:
        hits = np.zeros(len(self.stream), np.int8)
        gs = {text_n[i:i + G] for i in range(len(text_n) - G + 1)}
        for g in gs:
            for p in self.index.get(g, ()):
                hits[p] = 1
        return hits, len(gs)

    def locate(self, text_n: str, min_frac: float = 0.3, max_regions: int = 1,
               repeat_frac: float = 0.8) -> list[np.ndarray]:
        """Regions (arrays of stream positions) where normalised text sits.

        The best window is always returned if it reaches min_frac of the text's n-grams. Further
        windows are returned only if they are near-exact repeats (>= repeat_frac), e.g. the same
        sentence printed on the cover and in the preface. Each region is one place in the document,
        so boilerplate that merely shares a few n-grams does not count.
        """
        L, n = len(text_n), len(self.stream)
        if L < G or n < G:
            return []
        hits, n_grams = self._hits(text_n)
        W = min(L, n)
        cs = np.concatenate([[0], np.cumsum(hits, dtype=np.int64)])
        win = cs[W:] - cs[:-W]
        regions = []
        for k in range(max_regions):
            s0 = int(win.argmax())
            need = (min_frac if k == 0 else repeat_frac) * n_grams
            if win[s0] < need or win[s0] == 0:
                break
            pos = np.nonzero(hits[s0:s0 + W])[0] + s0
            regions.append(pos)
            lo, hi = max(0, s0 - W + 1), min(len(win), s0 + W)
            win[lo:hi] = 0  # do not pick an overlapping window again
        return regions

    def page_text(self, page: int) -> str:
        """Normalised text-layer characters of one page (pages are contiguous in the stream)."""
        idx = np.nonzero(self.page_of == page)[0]
        return self.stream[idx[0]:idx[-1] + 1] if len(idx) else ''

    def page_bbox(self, pos: np.ndarray) -> list[tuple[int, tuple]]:
        """Union bbox per page for a set of stream positions (for display)."""
        out = []
        for p in np.unique(self.page_of[pos]):
            b = self.boxes[pos[self.page_of[pos] == p]]
            out.append((int(p), (float(b[:, 0].min()), float(b[:, 1].min()), float(b[:, 2].max()), float(b[:, 3].max()))))
        return out
