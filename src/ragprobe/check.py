"""Check one parser's output for one document, without questions or an LLM.

Meant to run on every document at ingestion time. It compares the output with the PDF's own text
layer, page by page, and catches what a quality score on sampled questions cannot:
  - an error, a crash or a timeout
  - text pages the parser returned (almost) empty and whose text is nowhere else in the output
  - scanned pages (no text layer) for which the parser produced no text, i.e. no OCR happened
  - low overall coverage of the text layer
It does not judge reading order or table structure: text that is present but scrambled passes.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .textlayer import TextLayer
from .textnorm import grams, norm

MIN_PAGE_CHARS = 200    # text pages smaller than this are not judged on their own
LOST_PAGE = 0.3         # page coverage below this = page lost
FAIL_COVERAGE = 0.8     # document coverage below this = fail
WARN_COVERAGE = 0.95
OCR_MIN_CHARS = 20      # a scanned page with fewer output chars than this got no OCR


@dataclass
class Check:
    parser: str
    status: str                     # 'ok' | 'warn' | 'fail'
    coverage: float | None          # share of the text layer's character 3-grams found in the output
    lost_pages: list[int] = field(default_factory=list)       # 0-based
    no_ocr_pages: list[int] = field(default_factory=list)     # scanned pages left empty
    ocr_pages: int = 0              # scanned pages with output text (present, but not verifiable)
    error: str | None = None
    seconds: float | None = None

    @property
    def reasons(self) -> list[str]:
        r = []
        if self.error:
            r.append(f'error: {self.error[:120]}')
        if self.lost_pages:
            r.append(f'{len(self.lost_pages)} text page(s) lost: {[p + 1 for p in self.lost_pages][:10]}')
        if self.no_ocr_pages:
            r.append(f'{len(self.no_ocr_pages)} scanned page(s) without text: {[p + 1 for p in self.no_ocr_pages][:10]}')
        if self.coverage is not None and self.coverage < WARN_COVERAGE:
            r.append(f'text-layer coverage {self.coverage:.0%}')
        if self.ocr_pages:
            r.append(f'{self.ocr_pages} OCR page(s) not verifiable')
        return r


def check_parse(tl: TextLayer, parsed: dict, parser: str = '') -> Check:
    if parsed.get('error') and not parsed.get('pages'):
        return Check(parser, 'fail', None, error=parsed['error'], seconds=parsed.get('seconds'))
    pages = parsed.get('pages') or []
    out_n = [norm(p) for p in pages]
    whole = grams(''.join(out_n))
    covered = total = 0
    lost, no_ocr, ocr = [], [], 0
    for pg in tl.pages:
        got = len(out_n[pg.no]) if pg.no < len(out_n) else 0
        if pg.kind == 'scanned':
            if got < OCR_MIN_CHARS:
                no_ocr.append(pg.no)
            else:
                ocr += 1
            continue
        if pg.n_chars < 20:
            continue
        g = grams(tl.page_text(pg.no))
        hit = len(g & whole)
        covered += hit
        total += len(g)
        if pg.n_chars >= MIN_PAGE_CHARS and hit < LOST_PAGE * len(g):
            lost.append(pg.no)
    cov = round(covered / total, 3) if total else None
    if parsed.get('error') or lost or no_ocr or (cov is not None and cov < FAIL_COVERAGE):
        status = 'fail'
    elif (cov is not None and cov < WARN_COVERAGE) or ocr:
        status = 'warn'
    else:
        status = 'ok'
    return Check(parser, status, cov, lost, no_ocr, ocr, parsed.get('error'), parsed.get('seconds'))


def better(a: Check, b: Check) -> Check:
    """The more usable of two checks of the same document (for when every parser failed)."""
    rank = {'ok': 0, 'warn': 1, 'fail': 2}
    key = lambda c: (rank[c.status], len(c.lost_pages) + len(c.no_ocr_pages), -(c.coverage or 0))
    return a if key(a) <= key(b) else b
