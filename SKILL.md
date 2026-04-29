---
name: getbib
description: "用低幻觉工作流为一篇或多篇学术论文获取可靠的 BibTeX。当用户提供论文标题和可选作者信息，并希望得到：(1) 带理由的权威候选链接，(2) 通过浏览器实际获取而不是猜测生成的 BibTeX，(3) 类似 bib_link_candidates.md 这样的可审阅过程文档，或 (4) 多篇论文的批量 BibTeX 收集结果时，应使用此 skill。"
user-invocable: true
triggers:
  - bibtex
  - bib
  - citation
  - bibliography
  - paper reference
  - academic paper
  - 论文引用
  - 文献
---

# Getbib

## 工作流

### 1. 收集输入

支持以下输入形式：

- 单篇论文：
  - 仅 `title`
  - `title + author`
- 批量论文：
  - 在 prompt 中重复给出多个标题
  - 带 `title` 和可选 `author` 列的 `csv` / `tsv`
  - 形如 `{title, author}` 数组的 `json` / `jsonl`
  - 每行一个标题，或使用 `title<TAB>author` 格式的 `txt`

如果用户没有提供批量输入文件，就根据对话内容隐式构造输入，并用重复的 `--title` 和可选的 `--author` 调用脚本。

### 2. 搜索链接

默认使用 agent 自带的 web search 工具为每篇论文搜索最合适的发表链接。搜索时遵循 [来源路由](references/source-routing.md) 中的优先级。

如果项目根目录下存在 `config.json`（Grok 或其他 OpenAI 兼容搜索 API 配置），则改用内置的 `scripts/grok_search.py` 自动搜索，无需 agent 手动搜索。`config.json` 中的 `base_url` 支持填写任何 OpenAI 兼容端点（不限于 Grok）。

两种搜索方式的结果都需要整理为链接 JSON 格式：

```json
[
  {"title": "Attention Is All You Need", "url": "https://dblp.org/rec/conf/nips/VaswaniSPUJGKP17.html"},
  {"title": "BERT", "url": "https://openreview.net/forum?id=..."}
]
```

### 3. 运行编排脚本

默认模式（agent 自行搜索链接后调用）：

`python3 scripts/getbib.py --title "Paper Title" --links-json links.json`

Grok 模式（有 `config.json`）：

`python3 scripts/getbib.py --title "Paper Title" [--author "Author Name"]`

批量模式：

`python3 scripts/getbib.py --input papers.csv [--links-json links.json]`

常用选项：

- `--output-dir <dir>`：将所有输出写入指定目录
- `--links-json <file>`：使用预先准备好的链接 JSON，跳过 Grok 搜索
- `--mode links`：只生成可审阅的链接文档（仅在 Grok 模式下有意义）
- `--mode both`：同时生成链接文档和最终 BibTeX（默认）
- `--keep-cache`：保留中间 JSON 产物

### 4. 交付输出

默认会在输出目录中生成以下文件：

- `bib_link_candidates.md`：推荐链接、选择理由以及返回的来源 URL
- `playwright_route.bib`：通过浏览器驱动提取流程获取的最终 BibTeX
- `.cache/grok_bib_links/*.json`：原始 Grok 检索结果
- `.cache/playwright_results.json`：逐篇论文的提取结果
- `summary.json`：本次运行摘要

### 5. 验证与错误恢复

运行完成后，检查 `summary.json` 中每篇论文的状态：

- **提取成功**：核对 `playwright_route.bib` 中的标题是否与请求标题一致。若不一致（常见于 OpenReview），在输出中明确标注差异，让用户确认。
- **提取失败**：按 [来源路由](references/source-routing.md) 优先级尝试下一个备选来源重新搜索并提取。若所有来源均失败，标记该论文为失败并告知用户，不要自行猜测 BibTeX。
- **搜索无结果**：告知用户未找到可靠链接，建议手动提供发表 URL 后重试。

### 6. 交付审阅

在向用户总结结果时：

- 把 `bib_link_candidates.md` 视为第一层审阅界面。
- 将 `playwright_route.bib` 视为比模型直接生成的 BibTeX 更高置信，因为它是从推荐来源页面实际提取得到的。
- 汇报成功/失败数量，并对失败论文给出下一步建议。

## 资源

| 文件 | 用途 |
|---|---|
| `scripts/getbib.py` | 主入口脚本，支持单篇和批量模式 |
| `scripts/grok_search.py` | 联网搜索脚本，从 `config.json` 读取配置 |
| `scripts/playwright_fetch.mjs` | 浏览器驱动提取器，由 getbib.py 调用 |
| `config.example.json` | 搜索 API 配置模板 |

详细的来源路由优先级和提取策略见 [references/source-routing.md](references/source-routing.md)。
