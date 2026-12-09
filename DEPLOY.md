# 部署到魔搭创空间

入口文件是 `app.py`（Gradio），依赖写在 `requirements.txt`。代码不用改，下面几项用环境变量控制。

## 环境变量（在创空间的设置页面配置）

| 变量 | 作用 | 建议值 |
|---|---|---|
| `DEEPSEEK_API_KEY` | 访客不填 key 时，用这个 key 出题；不设就只做页面体检 | 你的 key（设成密钥 / secret） |
| `RAGPROBE_MAX_FILES` | 每次最多几个文件 | 5 |
| `RAGPROBE_MAX_PAGES` | 每次最多几页 | 40 |
| `RAGPROBE_MAX_MB` | 单个文件大小上限 | 20 |
| `RAGPROBE_MAX_QUESTIONS` | 每份文档最多几道题 | 12 |
| `RAGPROBE_PARSERS` | 网页上可选的解析器 | `pymupdf,docling` |
| `HF_ENDPOINT` | 下载模型用的地址；不设时，连不上 huggingface.co 会自动改用 hf-mirror | 不设 |

## 步骤

1. 在 [魔搭创空间](https://www.modelscope.cn/studios) 新建一个创空间：SDK 选 Gradio，硬件选免费 CPU，名称例如 `ragprobe`。
2. 在创空间的设置里添加 `DEEPSEEK_API_KEY`。
3. 在个人中心的“访问令牌”页面生成一个 git 令牌。
4. 把创空间的仓库克隆下来，复制进 `app.py`、`requirements.txt`、`src/`，再推送：
   ```bash
   git clone https://oauth2:<令牌>@www.modelscope.cn/studios/<用户名>/ragprobe.git
   ```
5. 推送后平台会自动构建。第一次构建要装 Docling 和 torch，比较慢。启动后，后台会先跑一遍 Docling 和向量模型，把模型下载好。

## 成本

每份文档按每页 3–8 道题出，一份文档调用 2–4 次 LLM。用 `deepseek-flash`，4 份文档 42 道题约 4.6 万 tokens。
