"""Adapter: Docling (default pipeline). Usage: python run_docling.py in.pdf out.json"""
import json, sys, time

src, dst = sys.argv[1:3]
t = time.time()
try:
    from docling.document_converter import DocumentConverter
    doc = DocumentConverter().convert(src).document
    pages = [doc.export_to_markdown(page_no=i) for i in range(1, doc.num_pages() + 1)]
    err = None
except Exception as e:
    pages, err = [], repr(e)
json.dump({'pages': pages, 'seconds': time.time() - t, 'error': err}, open(dst, 'w', encoding='utf-8'), ensure_ascii=False)
