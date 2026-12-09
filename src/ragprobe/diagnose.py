"""Question-free checks: what kind of pages a document has, and which pages a parser silently lost.

A page counts as lost when the parser returned (almost) nothing for it while another source says
there is text: the PDF text layer, or another parser's output (for scanned pages without a text layer).
"""
from __future__ import annotations

from dataclasses import dataclass

from .textlayer import TextLayer
from .textnorm import coverage, norm

MIN_CHARS = 200     # ignore pages with less text than this
LOST_RATIO = 0.3    # parser output below this share of the reference = lost


@dataclass
class PageLoss:
    doc: str
    page: int
    parser: str
    got: int          # normalised chars the parser produced
    expected: int     # reference chars
    reference: str    # 'text layer' or the name of the parser that did find the text


def page_lengths(parsed: dict, n_pages: int) -> list[int]:
    pages = parsed.get('pages') or []
    return [len(norm(pages[i])) if i < len(pages) else 0 for i in range(n_pages)]


def find_lost_pages(tl: TextLayer, parsed_by_parser: dict[str, dict]) -> list[PageLoss]:
    """A page is lost when the parser's page is (nearly) empty AND the page's text is not found anywhere
    else in that parser's output (parsers may move content, e.g. a table spanning two pages)."""
    n = len(tl.pages)
    lengths = {p: page_lengths(v, n) for p, v in parsed_by_parser.items()}
    page_norm = {p: [norm(x) for x in (v.get('pages') or [])] for p, v in parsed_by_parser.items()}
    whole = {p: ''.join(x) for p, x in page_norm.items()}
    losses = []
    for pg in tl.pages:
        ref_text = tl.page_text(pg.no)
        for p, ls in lengths.items():
            got = ls[pg.no]
            if pg.n_chars >= MIN_CHARS:
                if got < LOST_RATIO * pg.n_chars and coverage(ref_text, whole[p]) < LOST_RATIO:
                    losses.append(PageLoss(tl.doc, pg.no, p, got, pg.n_chars, 'text layer'))
            else:  # no usable text layer: compare with the best other parser
                best_p, best = max(((q, l[pg.no]) for q, l in lengths.items() if q != p), key=lambda x: x[1], default=(None, 0))
                if best >= MIN_CHARS and got < LOST_RATIO * best:
                    other = page_norm[best_p][pg.no]
                    if coverage(other, whole[p]) < LOST_RATIO:
                        losses.append(PageLoss(tl.doc, pg.no, p, got, best, best_p))
    return losses


def doc_profile(tl: TextLayer) -> dict:
    kinds = [p.kind for p in tl.pages]
    return {
        'doc': tl.doc,
        'pages': len(tl.pages),
        'scanned_pages': kinds.count('scanned'),
        'mixed_pages': kinds.count('mixed'),
        'tall_pages': sum(p.very_tall for p in tl.pages),
        'text_chars': len(tl.stream),
    }
