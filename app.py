"""ragprobe web UI (Gradio). Runs locally with `python app.py`, and as-is on ModelScope Studio / Hugging Face Spaces.

Hosted limits are set with environment variables so a free CPU instance stays responsive:
  RAGPROBE_MAX_FILES (5)  RAGPROBE_MAX_PAGES (40)  RAGPROBE_MAX_MB (20)  RAGPROBE_MAX_QUESTIONS (12)
  RAGPROBE_PARSERS ("pymupdf,docling")  parsers offered in the UI
The server's own key (RAGPROBE_LLM_API_KEY / DEEPSEEK_API_KEY, e.g. a Space secret) is used when the
visitor does not enter one; without any key the app runs the free page check only.
"""
from __future__ import annotations

import html
import os
import queue
import shutil
import sys
import tempfile
import threading
import time


def _use_hf_mirror_if_blocked():
    """Hosts in mainland China often cannot reach huggingface.co; fall back to hf-mirror for model downloads.
    Must run before gradio / huggingface_hub are imported: huggingface_hub reads HF_ENDPOINT once at import."""
    if os.environ.get('HF_ENDPOINT'):
        return
    import urllib.request
    try:
        urllib.request.urlopen('https://huggingface.co', timeout=5)
    except Exception as e:
        os.environ['HF_ENDPOINT'] = 'https://hf-mirror.com'
        print(f'huggingface.co unreachable ({e!r}); using {os.environ["HF_ENDPOINT"]}', flush=True)


_use_hf_mirror_if_blocked()

import fitz  # noqa: E402
import gradio as gr  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'src'))
from ragprobe.llm import LLM, load_dotenv  # noqa: E402
from ragprobe.pipeline import run  # noqa: E402
from ragprobe.report import render  # noqa: E402

load_dotenv()
MAX_FILES = int(os.environ.get('RAGPROBE_MAX_FILES', 5))
MAX_PAGES = int(os.environ.get('RAGPROBE_MAX_PAGES', 40))
MAX_MB = float(os.environ.get('RAGPROBE_MAX_MB', 20))
MAX_Q = int(os.environ.get('RAGPROBE_MAX_QUESTIONS', 12))
PARSERS = [p.strip() for p in os.environ.get('RAGPROBE_PARSERS', 'pymupdf,docling').split(',') if p.strip()]
CHUNKERS = ['block:512', 'block:512:squeeze', 'fixed:512:64']
SERVER_KEY = bool(os.environ.get('RAGPROBE_LLM_API_KEY') or os.environ.get('DEEPSEEK_API_KEY'))

INTRO = f"""
# ragprobe：你的 PDF 在 RAG 里掉分掉在哪

上传几份 PDF，选要对比的解析器和分块方式。ragprobe 会：
1. **解析自检与分流**：把每个解析器的输出和 PDF 文本层逐页对比，找出整页丢失、扫描页没读出文字的情况；再按版面（扫描页、超长页、多栏、表格）给每份文档选解析器，自检不通过就换一个。不需要 API key。
2. **出题**：用 LLM 从 PDF 自带的文本层出题，证据记成原文里的位置，不偏向任何解析器。
3. **逐题追踪**：每个“解析器 × 分块”组合检索一遍，记下每道题是命中了，还是丢在了解析、分块或检索环节。

文档很多时，在本地用 `ragprobe learn` 学出分流规则，再用 `ragprobe ingest` 批量处理，见源码说明。

限制：最多 {MAX_FILES} 个文件、共 {MAX_PAGES} 页、每个文件不超过 {MAX_MB:g} MB。在免费 CPU 上，Docling 每页约 5–10 秒。
[源码与说明](https://github.com/usercjr/ragprobe) · [背后的实验](https://github.com/usercjr/zh-pdf-parser-rag-bakeoff)
"""

PRIVACY = ('**隐私**：文件只在这次运行的临时目录里处理，结束后删除。出题时，PDF 里的文字片段会发给 LLM 服务商'
           '（默认 DeepSeek）。不要上传保密文档。')


def check_files(files) -> tuple[list[str], str | None]:
    if not files:
        return [], '请先上传 PDF。'
    paths = [f if isinstance(f, str) else f.name for f in files]
    if len(paths) > MAX_FILES:
        return [], f'最多 {MAX_FILES} 个文件，你上传了 {len(paths)} 个。'
    pages = 0
    for p in paths:
        if not p.lower().endswith('.pdf'):
            return [], f'{os.path.basename(p)} 不是 PDF。'
        if os.path.getsize(p) > MAX_MB * 1e6:
            return [], f'{os.path.basename(p)} 超过 {MAX_MB:g} MB。'
        try:
            with fitz.open(p) as d:
                pages += d.page_count
        except Exception:
            return [], f'{os.path.basename(p)} 打不开，可能已损坏或加密。'
    if pages > MAX_PAGES:
        return [], f'一共 {pages} 页，超过上限 {MAX_PAGES} 页。请少传几份，或者先截取一部分页面。'
    return paths, None


def iframe(report_path: str) -> str:
    doc = open(report_path, encoding='utf-8').read()
    return (f'<iframe srcdoc="{html.escape(doc, quote=True)}" '
            'style="width:100%;height:900px;border:1px solid #ddd;border-radius:6px"></iframe>')


def analyze(files, parsers, chunkers, n_questions, api_key):
    paths, err = check_files(files)
    if err:
        yield err, '', gr.update(visible=False)
        return
    if not parsers:
        yield '请至少选一个解析器。', '', gr.update(visible=False)
        return
    chunkers = chunkers or ['block:512']
    key = (api_key or '').strip()
    llm, note = None, ''
    if key or SERVER_KEY:
        try:
            llm = LLM(api_key=key or None)
        except Exception as e:
            yield f'LLM 设置有误：{e}', '', gr.update(visible=False)
            return
    else:
        note = '没有 API key，这次只做页面体检。\n'

    work = tempfile.mkdtemp(prefix='ragprobe_')
    pdf_dir = os.path.join(work, 'pdf')
    os.makedirs(pdf_dir)
    for p in paths:
        shutil.copy(p, os.path.join(pdf_dir, os.path.basename(p)))

    logs, q = [note] if note else [], queue.Queue()
    box = {}

    def job():
        try:
            box['res'] = run(pdf_dir, os.path.join(work, 'out'), list(parsers), list(chunkers), int(n_questions),
                             llm=llm, diagnose_only=llm is None, on_log=lambda m: q.put(m))
        except BaseException as e:  # SystemExit included: report it in the UI
            box['err'] = e

    t = threading.Thread(target=job, daemon=True)
    t.start()
    started = time.time()
    while t.is_alive() or not q.empty():
        try:
            logs.append(q.get(timeout=1))
        except queue.Empty:
            pass
        yield '\n'.join(logs[-30:]) + f'\n… 已运行 {time.time() - started:.0f} 秒', '', gr.update(visible=False)
    if 'err' in box:
        shutil.rmtree(pdf_dir, ignore_errors=True)
        yield '\n'.join(logs[-30:]) + f'\n出错了：{box["err"]!r}', '', gr.update(visible=False)
        return
    report = render(box['res'], os.path.join(work, 'report.html'))
    shutil.rmtree(pdf_dir, ignore_errors=True)            # uploaded files: delete now
    shutil.rmtree(os.path.join(work, 'out', 'parsed'), ignore_errors=True)
    logs.append(f'完成，用时 {time.time() - started:.0f} 秒。')
    yield '\n'.join(logs[-30:]), iframe(report), gr.update(value=report, visible=True)


def build() -> gr.Blocks:
    with gr.Blocks(title='ragprobe') as demo:
        gr.Markdown(INTRO)
        with gr.Row():
            with gr.Column(scale=1):
                files = gr.File(label='PDF 文件', file_count='multiple', file_types=['.pdf'])
                parsers = gr.CheckboxGroup(PARSERS, value=PARSERS[:2], label='解析器')
                chunkers = gr.CheckboxGroup(CHUNKERS, value=CHUNKERS[:2], label='分块方式',
                                            info='block = 按段落；squeeze = 先压掉表格对齐空格；fixed = 固定长度')
                n_q = gr.Slider(4, MAX_Q, value=min(8, MAX_Q), step=1, label='每份文档出几道题')
                key = gr.Textbox(label='你自己的 API key（可选）', type='password',
                                 placeholder='OpenAI 兼容，默认 DeepSeek。留空则' + ('用本站的 key' if SERVER_KEY else '只做页面体检'))
                go = gr.Button('开始分析', variant='primary')
                gr.Markdown(PRIVACY)
            with gr.Column(scale=2):
                log = gr.Textbox(label='进度', lines=10, max_lines=14, autoscroll=True)
                dl = gr.DownloadButton('下载报告 HTML', visible=False)
        out = gr.HTML()
        go.click(analyze, [files, parsers, chunkers, n_q, key], [log, out, dl], concurrency_limit=1)
    return demo


def warm_up():
    """Download parser and embedding models in the background, so the first visitor does not wait for them."""
    from ragprobe import parsers as P
    from ragprobe.scoring import Embedder
    work = tempfile.mkdtemp(prefix='ragprobe_warm_')
    pdf = os.path.join(work, 'warm.pdf')
    doc = fitz.open(); doc.new_page().insert_text((72, 72), 'ragprobe warm-up 预热'); doc.save(pdf); doc.close()
    for p in PARSERS:
        try:
            P.parse(p, pdf, os.path.join(work, f'{p}.json'))
        except Exception as e:
            print('warm-up failed for', p, e, flush=True)
    try:
        Embedder(cache_dir=os.path.join(work, 'emb')).encode(['预热'])
    except Exception as e:
        print('warm-up failed for embedder', e, flush=True)
    shutil.rmtree(work, ignore_errors=True)
    print('warm-up done', flush=True)


if __name__ == '__main__':
    if os.environ.get('RAGPROBE_WARM_UP', '1') == '1':
        threading.Thread(target=warm_up, daemon=True).start()
    # hosted (Linux) instances must listen on all interfaces; local Windows runs stay on localhost
    host = os.environ.get('GRADIO_SERVER_NAME') or ('0.0.0.0' if os.name != 'nt' else '127.0.0.1')
    build().queue(max_size=8).launch(server_name=host,
                                      server_port=int(os.environ.get('PORT', os.environ.get('GRADIO_SERVER_PORT', 7860))))
