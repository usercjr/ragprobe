"""Text normalisation shared by every stage, so parser output, chunks and evidence compare alike."""
import html
import re
import unicodedata

_WORD = re.compile(r'[\W_]+')


def canon(md: str) -> str:
    """Make every parser's Markdown look alike: HTML tables -> pipe rows, drop images and comments."""
    s = re.sub(r'(?i)<br\s*/?>', ' ', md)
    s = re.sub(r'(?i)</t[dh]>', ' | ', s)
    s = re.sub(r'(?i)</tr>', '\n', s)
    s = re.sub(r'<!--.*?-->', '', s, flags=re.S)
    s = re.sub(r'<[^>]+>', '', s)
    s = re.sub(r'!\[[^\]]*\]\([^)]*\)', '', s)
    return html.unescape(s)


def squeeze(md: str) -> str:
    """Remove alignment padding in Markdown tables (Docling pads every cell to the column width)."""
    s = re.sub(r'(?m)^\|(?=[^\n]*-)[-:| ]+\|[ \t]*$', '|---|', md)
    return re.sub(r'[ \t　]{2,}', ' ', s)


def norm(s: str) -> str:
    """Comparison form: NFKC, letters/digits/CJK only, lower case."""
    return _WORD.sub('', unicodedata.normalize('NFKC', canon(s))).lower()


def grams(s: str, n: int = 3) -> set:
    return {s[i:i + n] for i in range(max(1, len(s) - n + 1))} if s else set()


def coverage(needle_n: str, hay_n: str, n: int = 3) -> float:
    """Share of the needle's character n-grams that appear in the haystack (both already normalised)."""
    g = grams(needle_n, n)
    if not g:
        return 0.0
    return len(g & grams(hay_n, n)) / len(g)


def cjk_ratio(s: str) -> float:
    if not s:
        return 0.0
    return sum('一' <= c <= '鿿' for c in s) / len(s)
