"""ragprobe command line.

  ragprobe run DOCS_DIR [--parsers pymupdf,docling] [--chunkers block:512,block:512:squeeze]
                        [--questions N | --questions-file qa.jsonl] [--out ragprobe_out]
  ragprobe report OUT_DIR        re-render report.html from results.json
"""
from __future__ import annotations

import argparse
import os
import sys


def main(argv=None):
    sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser(prog='ragprobe', description='Find where your PDFs lose points in RAG.')
    sub = ap.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('run', help='parse, generate questions, score, write report')
    r.add_argument('docs', help='folder with PDF files')
    r.add_argument('--out', default='ragprobe_out')
    r.add_argument('--parsers', default='pymupdf,docling', help='comma list: pymupdf, docling, mineru')
    r.add_argument('--chunkers', default='block:512,block:512:squeeze', help='comma list of chunker specs')
    r.add_argument('--questions', type=int, default=12, help='LLM questions per document')
    r.add_argument('--questions-file', help='use existing QA pairs instead of the LLM (jsonl: doc, question, answer, evidence)')
    r.add_argument('--embed-model', default='BAAI/bge-small-zh-v1.5')
    rep = sub.add_parser('report', help='re-render report.html from OUT/results.json')
    rep.add_argument('out')
    a = ap.parse_args(argv)

    from .report import render
    if a.cmd == 'run':
        from .pipeline import run
        llm = None
        if not a.questions_file:
            from .llm import LLM
            llm = LLM()
        res = run(a.docs, a.out, [p.strip() for p in a.parsers.split(',')], [c.strip() for c in a.chunkers.split(',')],
                  a.questions, a.embed_model, a.questions_file, llm)
        path = render(res, os.path.join(a.out, 'report.html'))
        print(f'report: {os.path.abspath(path)}')
    elif a.cmd == 'report':
        import json
        res = json.load(open(os.path.join(a.out, 'results.json'), encoding='utf-8'))
        print(render(res, os.path.join(a.out, 'report.html')))


if __name__ == '__main__':
    main()
