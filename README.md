# ragprobe

**用你自己的 PDF，找出 RAG 掉分掉在哪一环：解析、分块，还是检索。**

**在线试用**：[魔搭创空间 · RAG 文档掉分诊断](https://www.modelscope.cn/studios/Reyn131/ragprobe)（免费 CPU，上传 PDF 即可，不需要自己的 API key）

> English: ragprobe runs your own PDFs through several parser × chunker combinations. It generates test questions from the PDF's own text layer (so no parser is favoured) and judges retrieval by *position* in the original document. For every question it reports where the evidence was lost: in parsing, in chunking, or in retrieval. It also flags pages a parser silently dropped.

## 为什么需要它

“哪个 PDF 解析器最好”在网上有很多横评，结论互相矛盾。我做过一次 [153 题的小实验](https://github.com/usercjr/zh-pdf-parser-rag-bakeoff)，结果是：

- 普通文档上，PyMuPDF4LLM、Docling、MinerU 差不多。差距只出现在扫描件、超长页这类难文档上，而且排名会反转。
- Docling 被低估了 14 分，原因不是解析得差，而是它表格里的对齐空格把分块撑爆了。
- 超长单页会被 Docling 和 MinerU **静默丢掉**，没有任何报错。

所以只看一个总分没有意义，要知道**你自己的文档**在哪一环丢了分。

## 它做什么

```
你的 PDF ──┬─ 页面体检：扫描页、超长页、哪个解析器把哪一页整页丢了（不需要 LLM）
           ├─ 出题：LLM 只读 PDF 文本层出题，证据记成“页码 + 字符位置 + 坐标”
           └─ 每个 解析器 × 分块 组合：检索 → 按位置判断是否命中 → 记下每道题丢在哪一环
                                                            ↓
                                                     report.html
```

报告里有：
- **各组合对比**：Recall@5、MRR，以及每道题的去向（命中 / 检索没排上 / 分块后对不上 / 解析丢失）。
- **难文档**：各组合差距大的文档排在前面，告诉你哪些文档上选型才重要。
- **页面体检**：被整页丢掉的页。
- **失败样例**：同一道题，各组合排第一的块并排对比。
- **结论**：根据结果给出的几条建议，例如“先调分块，再换解析器”。

## 快速开始

```bash
pip install -e .                                # 依赖：pymupdf、pymupdf4llm、sentence-transformers、openai
export DEEPSEEK_API_KEY=sk-...                  # 或者任何 OpenAI 兼容端点，见下文
ragprobe run ./my_pdfs --parsers pymupdf --questions 12
# 打开 ragprobe_out/report.html
```

Windows PowerShell 下这样设置 key：`$env:DEEPSEEK_API_KEY = "sk-..."`

### 解析器

每个解析器的依赖互相冲突，所以各自装在独立的虚拟环境里，用环境变量告诉 ragprobe 去哪个环境运行：

| 解析器 | 安装 | 环境变量 |
|---|---|---|
| `pymupdf` | 随 ragprobe 一起装 | 不需要 |
| `docling` | `pip install docling` | `RAGPROBE_PY_DOCLING=/path/to/venv/bin/python` |
| `mineru` | `pip install "mineru[pipeline]==3.4.5"` | `RAGPROBE_PY_MINERU=/path/to/venv/bin/python` |

解析结果缓存在 `ragprobe_out/parsed/`，重复运行不会重新解析。

### 分块方式

`--chunkers` 接受逗号分隔的列表：

- `block:512`：按 Markdown 空行切块，再拼到最多 512 字。
- `block:512:squeeze`：同上，先压掉表格对齐空格。
- `fixed:512:64`：固定 512 字窗口，重叠 64 字。

### LLM

可以用任何 OpenAI 兼容的端点：

| 环境变量 | 默认值 |
|---|---|
| `RAGPROBE_LLM_API_KEY`（或 `DEEPSEEK_API_KEY`） | – |
| `RAGPROBE_LLM_BASE_URL` | `https://api.deepseek.com` |
| `RAGPROBE_LLM_MODEL` | `deepseek-flash` |

每页调用一次，一份文档出 12 道题，大约 4 次调用。题目缓存在 `ragprobe_out/questions/` 里。

### 用已有的题

如果你已经有问答对，可以不用 LLM 出题：

```bash
ragprobe run ./my_pdfs --questions-file qa.jsonl
```

`qa.jsonl` 每行一道题：`{"doc": "文件名（不带 .pdf）", "question": "...", "answer": "...", "evidence": "原文片段"}`。`evidence` 也可以是片段列表。

## 怎么判断“检索对了”

这是整个工具最关键的部分。常见的做法都有问题：

| 判断方式 | 问题 |
|---|---|
| 答案字符串出现在块里 | 短答案（“2”“是”）到处都能匹配上 |
| 块和证据在同一页 | 太粗，一页有好几个块 |
| 证据原文的片段匹配 | 会被重复模板和相似数字骗；还需要人工标好证据 |
| LLM 当裁判 | 贵、慢，而且对不同解析器的格式不一定公平 |

ragprobe 用 PDF 自带的文本层当作和解析器无关的“坐标系”：

1. **出题**：LLM 只看文本层的文本块，必须原样引用证据。引用再回到文本层里定位，拿到位置。定位不到的题（例如编造的引用）会被丢弃。
2. **定位块**：每个解析器切出的块，也在文本层里找到它的位置。
3. **判断命中**：块的位置覆盖了证据位置的一半以上，才算命中。只是字面相似、但出现在别处的模板文字不算。同一段证据在文档里原样出现多次时，覆盖任意一处都算。

## 局限

- **扫描页**没有文本层，不出题，也无法按位置判断，只在页面体检里检查有没有被读出来。计划用一个独立的 OCR 提供坐标来补上。
- **表格**：解析器输出的表格文字顺序可能和文本层不同，这时块无法定位，会被记成“分块后对不上”。计划按单元格坐标对齐来解决。
- 默认向量模型是 `BAAI/bge-small-zh-v1.5`（CPU 上够快），可以用 `--embed-model BAAI/bge-m3` 换成更强的。
- 题目少时噪声大：每份文档 12 道题，5 分以内的差距不要当真。

## 路线图

- [ ] 扫描页：用独立 OCR 的坐标出题和定位
- [ ] 表格按单元格坐标对齐
- [ ] LLM 当裁判，并和位置判断对比、校准
- [ ] Web 界面（上传 PDF → 看报告），部署到魔搭创空间或 Hugging Face Spaces
- [ ] CI 回归模式：升级解析器或改分块参数时自动重跑并对比

## License

MIT
