# 来源路由

脚本已经实现了以下来源优先策略：

| 来源 | 提取策略 |
|---|---|
| `dblp` / `dblp.dagstuhl` | 从条目 URL 获取 `.bib` |
| `OpenReview` | API note 内容和 `_bibtex`，并修复标题不一致问题 |
| `arXiv` | 页面元数据 |
| `NeurIPS` / `PMLR` | 页面中的 BibTeX 入口 |
| `AMS` | 先从页面元数据提取 DOI，再获取 DOI 对应的 BibTeX |
| `IEEE` | 当页面未直接暴露 BibTeX 时，尝试使用页面中的 DOI 元数据 |
| `GitHub` / 模型卡 / 发布公告页 | `@misc` |

只有在已知某个特定来源结果错误时，才应覆盖脚本默认行为。不要在搜索未提供链接时自行按标题猜测其他来源。
