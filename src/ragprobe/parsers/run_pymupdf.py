"""Adapter: PyMuPDF4LLM. Usage: python run_pymupdf.py in.pdf out.json  ->  {"pages": [md, ...], "seconds", "error"}"""
import json, sys, time

src, dst = sys.argv[1:3]
t = time.time()
try:
    import pymupdf4llm
    pages = [c['text'] for c in pymupdf4llm.to_markdown(src, page_chunks=True, show_progress=False)]
    err = None
except Exception as e:  # report, do not crash the whole run
    pages, err = [], repr(e)
json.dump({'pages': pages, 'seconds': time.time() - t, 'error': err}, open(dst, 'w', encoding='utf-8'), ensure_ascii=False)
