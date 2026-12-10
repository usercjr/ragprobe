"""ragprobe command line.

  ragprobe run DOCS_DIR [--parsers pymupdf,docling] [--chunkers block:512,block:512:squeeze]
                        [--questions N | --questions-file qa.jsonl] [--out ragprobe_out]
      evaluate parser x chunker combinations on a sample of your documents
  ragprobe report OUT_DIR
      re-render report.html from results.json
  ragprobe learn OUT_DIR [--pdfs DOCS_DIR] [--chunker SPEC] [--policy policy.json]
      derive routing rules from an evaluation and replay them against every single parser
  ragprobe ingest DOCS_DIR [--policy policy.json] [--out ingest_out] [--parsers pymupdf,docling]
      parse a whole folder: route each document, check the output, fall back when the check fails
"""
from __future__ import annotations

import argparse
import json
import os
import sys


def _csv(s: str) -> list[str]:
    return [x.strip() for x in s.split(',') if x.strip()]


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
    le = sub.add_parser('learn', help='learn routing rules from a `run` output and compare them with single parsers')
    le.add_argument('out', help='output folder of `ragprobe run` (needs 2+ parsers)')
    le.add_argument('--pdfs', help='the PDFs that run evaluated (default: the folder recorded in results.json)')
    le.add_argument('--chunker', help='use this chunker for every parser (default: each parser with its best chunker)')
    le.add_argument('--margin', type=float, default=3.0, help='recall points worth giving up for a faster parser')
    le.add_argument('--policy', default=None, help='where to write the policy (default: OUT/policy.json)')
    ing = sub.add_parser('ingest', help='parse a folder for indexing: route, check, fall back')
    ing.add_argument('docs', help='folder with PDF files')
    ing.add_argument('--policy', help='policy.json from `ragprobe learn` (default: built-in rules)')
    ing.add_argument('--out', default='ingest_out')
    ing.add_argument('--parsers', help='parsers installed here (default: all known); others are skipped')
    a = ap.parse_args(argv)

    if a.cmd == 'run':
        from .pipeline import run
        from .report import render
        llm = None
        if not a.questions_file:
            from .llm import LLM
            llm = LLM()
        res = run(a.docs, a.out, _csv(a.parsers), _csv(a.chunkers), a.questions, a.embed_model, a.questions_file, llm)
        path = render(res, os.path.join(a.out, 'report.html'))
        print(f'report: {os.path.abspath(path)}')
    elif a.cmd == 'report':
        from .report import render
        res = json.load(open(os.path.join(a.out, 'results.json'), encoding='utf-8'))
        print(render(res, os.path.join(a.out, 'report.html')))
    elif a.cmd == 'learn':
        from .routing import TAG_LABEL, compare, learn, load_eval
        pdfs = a.pdfs or json.load(open(os.path.join(a.out, 'results.json'), encoding='utf-8'))['settings'].get('pdf_dir')
        if not pdfs:
            raise SystemExit('results.json does not record the PDF folder; pass --pdfs')
        docs, parsers, chunkers = load_eval(a.out, pdfs, a.chunker)
        if len(parsers) < 2:
            raise SystemExit('routing needs an evaluation with at least two parsers')
        policy = learn(docs, parsers, a.margin)
        policy['chunkers'] = chunkers  # the chunker each parser was judged with; use it with that parser
        path = a.policy or os.path.join(a.out, 'policy.json')
        json.dump(policy, open(path, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        print(f'{len(docs)} docs, {sum(d.n_q for d in docs)} questions; chunkers: ' + ', '.join(f'{p}={c}' for p, c in chunkers.items()))
        print(f"default: {policy['default']} ({policy['default_why']})")
        for rule in policy['rules']:
            print(f"  {rule['tag']} ({TAG_LABEL[rule['tag']]}) -> {rule['parser']}: {rule['why']}")
        print(f"fallback when the check fails: {policy['fallback'] or 'none'}")
        print(f'policy written to {path}\n')
        print(f"{'strategy':40} {'R@5':>6} {'parse min':>10} {'failed docs':>12} {'bad pages':>10}")
        for o in compare(docs, parsers, policy, a.margin):
            print(f'{o.name:40} {o.recall:6} {o.seconds / 60:10.1f} {o.failed_docs:12} {o.bad_pages:10}')
        print('\nfailed docs / bad pages: outputs that fail the check (lost text pages, scanned pages without text).')
    elif a.cmd == 'ingest':
        from .ingest import ingest
        from .routing import load_policy
        ingest(a.docs, a.out, load_policy(a.policy), _csv(a.parsers) if a.parsers else None)


if __name__ == '__main__':
    main()
