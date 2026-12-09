"""Run each parser in its own interpreter.

Parsers have conflicting dependencies (torch versions, paddle, onnxruntime...), so each adapter is a
standalone script run as a subprocess. Point a parser at its own virtual env with an environment
variable, e.g. RAGPROBE_PY_DOCLING=/path/to/docling-venv/bin/python. Without one, the current
interpreter is used.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PARSERS = {'pymupdf': 'run_pymupdf.py', 'docling': 'run_docling.py', 'mineru': 'run_mineru.py'}


def python_for(parser: str) -> str:
    return os.environ.get(f'RAGPROBE_PY_{parser.upper()}', sys.executable)


def parse(parser: str, pdf: str, out_json: str, timeout: int = 3600) -> dict:
    """Parse one PDF (cached in out_json). Returns {"pages": [...], "seconds": float, "error": str|None}."""
    if parser not in PARSERS:
        raise ValueError(f'unknown parser {parser!r}; choose from {sorted(PARSERS)}')
    if not os.path.exists(out_json):
        os.makedirs(os.path.dirname(out_json), exist_ok=True)
        env = dict(os.environ, PYTHONIOENCODING='utf-8')
        try:
            r = subprocess.run([python_for(parser), os.path.join(HERE, PARSERS[parser]), pdf, out_json],
                               capture_output=True, text=True, encoding='utf-8', errors='replace',
                               timeout=timeout, env=env)
            if not os.path.exists(out_json):  # adapter crashed before writing (e.g. segfault)
                err = f'exit {r.returncode}: ' + (r.stderr or '')[-800:]
                json.dump({'pages': [], 'seconds': None, 'error': err}, open(out_json, 'w', encoding='utf-8'))
        except subprocess.TimeoutExpired:
            json.dump({'pages': [], 'seconds': timeout, 'error': f'timeout after {timeout}s'},
                      open(out_json, 'w', encoding='utf-8'))
    return json.load(open(out_json, encoding='utf-8'))
