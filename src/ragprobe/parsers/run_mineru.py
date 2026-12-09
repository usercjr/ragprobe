"""Adapter: MinerU pipeline backend (3.x CLI). Usage: python run_mineru.py in.pdf out.json

Runs the `mineru` console script that sits next to this interpreter, then turns content_list.json
into one Markdown string per page.
"""
import glob, json, os, subprocess, sys, tempfile, time

src, dst = sys.argv[1:3]
name = os.path.splitext(os.path.basename(src))[0]
bindir = os.path.dirname(sys.executable)
exe = next((p for p in (os.path.join(bindir, 'mineru.exe'), os.path.join(bindir, 'mineru')) if os.path.exists(p)), 'mineru')
t = time.time()
pages, err = [], None
try:
    import fitz
    n = fitz.open(src).page_count
    with tempfile.TemporaryDirectory() as tmp:
        r = subprocess.run([exe, '-p', src, '-o', tmp, '-b', 'pipeline', '-l', os.environ.get('MINERU_LANG', 'ch')],
                           capture_output=True, text=True, encoding='utf-8', errors='replace')
        cl = glob.glob(f'{tmp}/{name}/*/{name}_content_list.json')
        if not cl:
            raise RuntimeError('no output: ' + (r.stderr or '')[-500:])
        pages = [''] * n
        for b in json.load(open(cl[0], encoding='utf-8')):
            i, kind = b.get('page_idx', 0), b.get('type')
            if kind in ('text', 'equation'):
                s = b.get('text', '')
                if b.get('text_level'):
                    s = '#' * b['text_level'] + ' ' + s
            elif kind == 'table':
                s = '\n'.join(b.get('table_caption', []) + [b.get('table_body', '')] + b.get('table_footnote', []))
            elif kind == 'list':
                s = '\n'.join(b.get('list_items', []))
            else:
                s = '\n'.join(b.get('image_caption', []) or b.get('img_caption', []))
            if s.strip():
                pages[min(i, n - 1)] += s + '\n\n'
except Exception as e:
    err = repr(e)
json.dump({'pages': pages, 'seconds': time.time() - t, 'error': err}, open(dst, 'w', encoding='utf-8'), ensure_ascii=False)
