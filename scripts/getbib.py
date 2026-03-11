#!/usr/bin/env python3
import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_DIR / "scripts"
GROK_SCRIPT = SCRIPTS_DIR / "grok_search.py"
PLAYWRIGHT_SCRIPT = SCRIPTS_DIR / "playwright_fetch.mjs"
PLAYWRIGHT_RUNTIME = SCRIPTS_DIR / ".playwright_runtime"


def slugify(text: str) -> str:
    text = text.strip().lower()
    text = text.replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", "-", text)
    text = re.sub(r"-{2,}", "-", text).strip("-")
    return text or "paper"


def unique_key(title: str, seen: set[str]) -> str:
    base = slugify(title)[:64]
    key = base
    idx = 2
    while key in seen:
        suffix = f"-{idx}"
        key = f"{base[: max(1, 64 - len(suffix))]}{suffix}"
        idx += 1
    seen.add(key)
    return key


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Low-hallucination BibTeX retrieval via Grok links + Playwright.")
    parser.add_argument("--title", action="append", default=[], help="Paper title. Repeat for batch mode.")
    parser.add_argument("--author", action="append", default=[], help="Optional author aligned with --title.")
    parser.add_argument("--input", help="Batch input file: txt, csv, tsv, json, or jsonl.")
    parser.add_argument("--output-dir", help="Directory for outputs. Defaults to ./getbib-output-YYYYmmdd-HHMMSS")
    parser.add_argument("--mode", choices=["links", "both"], default="both", help="Only links or links + Playwright BibTeX.")
    parser.add_argument("--links-json", help="Pre-built links JSON file. Skips Grok search; goes straight to Playwright.")
    parser.add_argument("--keep-cache", action="store_true", help="Keep intermediate cache directories.")
    return parser.parse_args()


def load_batch_file(path: Path) -> list[dict]:
    suffix = path.suffix.lower()
    if suffix in {".json"}:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            raise ValueError("JSON input must be an array of objects.")
        return [{"title": str(item["title"]).strip(), "author": str(item.get("author", "")).strip()} for item in data]
    if suffix in {".jsonl"}:
        rows = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            rows.append({"title": str(item["title"]).strip(), "author": str(item.get("author", "")).strip()})
        return rows
    if suffix in {".csv", ".tsv"}:
        delimiter = "\t" if suffix == ".tsv" else ","
        with path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle, delimiter=delimiter)
            return [{"title": str(row["title"]).strip(), "author": str(row.get("author", "")).strip()} for row in reader if row.get("title")]
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        if "\t" in line:
            title, author = line.split("\t", 1)
            rows.append({"title": title.strip(), "author": author.strip()})
        else:
            rows.append({"title": line, "author": ""})
    return rows


def collect_items(args: argparse.Namespace) -> list[dict]:
    items = []
    if args.input:
        items.extend(load_batch_file(Path(args.input)))
    if args.title:
        if args.author and len(args.author) not in {0, len(args.title)}:
            raise ValueError("--author must be omitted or repeated the same number of times as --title.")
        authors = args.author if args.author else [""] * len(args.title)
        for title, author in zip(args.title, authors):
            items.append({"title": title.strip(), "author": author.strip()})
    items = [item for item in items if item["title"]]
    if not items:
        raise ValueError("No paper titles provided.")
    seen = set()
    for item in items:
        item["key"] = unique_key(item["title"], seen)
    return items


def build_query(item: dict) -> str:
    author_clause = f"（第一作者 {item['author']}）" if item.get("author") else ""
    return (
        f"请检索论文“{item['title']}”{author_clause}。"
        "判断它是否已有正式会议或期刊录用。"
        "若已正式发表，请优先返回便于程序稳定抓取 BibTeX 的正式条目链接。"
        "优先级如下：dblp 论文条目页、doi.org DOI 落地链接、proceedings.neurips.cc、proceedings.mlr.press、OpenReview、arXiv abs 页面、AMS 官方页面、ieeexplore。"
        "若 dblp 和 Google Scholar 都没有，再返回官方会议、期刊、出版社或 OpenReview 的正式条目链接；"
        "不要把 arXiv 作为已正式发表论文的首选。"
        "若尚未正式发表，可返回 arXiv 作为首选。"
        "不要优先返回 neurips.cc/virtual、openaccess.thecvf.com 的 HTML/PDF 页面、作者主页、项目页、demo 页、搜索结果页。"
        "如果某个链接虽然相关但不利于程序抓取 BibTeX，也不要放在 sources 第一条。"
        "请把最推荐链接放在 sources 第一条，把其他相关链接继续放进 sources。"
        "content 里请简短写出 status、preferred_url、reason。"
    )


def run_grok(query: str) -> dict:
    max_attempts = 3
    errors: list[str] = []
    for attempt in range(1, max_attempts + 1):
        process = subprocess.run(
            ["python3", str(GROK_SCRIPT), "--query", query],
            capture_output=True,
            text=True,
            check=False,
        )
        if process.returncode == 0:
            return json.loads(process.stdout)
        detail = process.stdout.strip() or process.stderr.strip() or f"grok_search failed: {process.returncode}"
        errors.append(f"attempt_{attempt}:{detail}")
        if attempt < max_attempts:
            time.sleep(min(6, attempt * 2))
    raise RuntimeError(" | ".join(errors))


def render_link_doc(items: list[dict], results: list[dict], out_path: Path) -> None:
    lines = [
        "# Bib 链接检索记录",
        "",
        "- 生成方式：使用 `grok-search` 检索可靠链接，再交给 Playwright 路径抓取 BibTeX。",
        "- 选择原则：正式发表优先 `dblp` / `Google Scholar` 条目；否则退回官方出版页、OpenReview 或 `arXiv`。",
        "- 说明：每篇下方 `Grok 返回地址` 保留完整返回，便于人工复查。",
        "",
    ]
    by_key = {row["key"]: row for row in results}
    for item in items:
        result = by_key[item["key"]]
        response = result.get("response") or {}
        sources = response.get("sources") or []
        content = (response.get("content") or response.get("raw") or "").strip()
        lines.append(f"## {item['key']}")
        lines.append("")
        lines.append(f"- 标题：{item['title']}")
        if item.get("author"):
            lines.append(f"- 作者提示：{item['author']}")
        lines.append(f"- 检索状态：{'成功' if result['ok'] else '失败'}")
        lines.append(f"- 推荐链接：{sources[0].get('url', '') if sources else ''}")
        lines.append(f"- Grok 摘要：{content}")
        lines.append("- Grok 返回地址：")
        if sources:
            for idx, source in enumerate(sources, start=1):
                title = (source.get("title") or "").strip()
                snippet = re.sub(r"\s+", " ", (source.get("snippet") or "").strip())
                suffix = []
                if title:
                    suffix.append(f"标题：{title}")
                if snippet:
                    suffix.append(f"摘要：{snippet}")
                lines.append(f"  {idx}. {source.get('url', '')}" + (f"；{'；'.join(suffix)}" if suffix else ""))
        else:
            lines.append("  1. （无返回地址）")
        lines.append("")
    out_path.write_text("\n".join(lines), encoding="utf-8")


def ensure_playwright_runtime() -> Path:
    PLAYWRIGHT_RUNTIME.mkdir(parents=True, exist_ok=True)
    package_json = PLAYWRIGHT_RUNTIME / "package.json"
    node_modules = PLAYWRIGHT_RUNTIME / "node_modules" / "playwright"
    if not package_json.exists():
        package_json.write_text(
            json.dumps(
                {
                    "name": "getbib-playwright-runtime",
                    "private": True,
                    "type": "module",
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    if not node_modules.exists():
        subprocess.run(["npm", "install", "playwright"], cwd=PLAYWRIGHT_RUNTIME, check=True, capture_output=True, text=True)
    return PLAYWRIGHT_RUNTIME


def run_playwright(items_path: Path, out_bib: Path, out_json: Path) -> None:
    runtime = ensure_playwright_runtime()
    runtime_script = runtime / "playwright_fetch.mjs"
    runtime_script.write_text(PLAYWRIGHT_SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")
    env = os.environ.copy()
    env["GETBIB_INPUT_JSON"] = str(items_path.resolve())
    env["GETBIB_OUTPUT_BIB"] = str(out_bib.resolve())
    env["GETBIB_OUTPUT_JSON"] = str(out_json.resolve())
    subprocess.run(["node", str(runtime_script)], cwd=runtime, env=env, check=True)


def load_links_json(path: Path, items: list[dict]) -> list[dict]:
    """Load pre-built links and align them with items by title or positional order."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("--links-json must be a JSON array.")
    by_title = {}
    for entry in data:
        title = str(entry.get("title", "")).strip().lower()
        if title:
            by_title[title] = entry
    enriched = []
    for idx, item in enumerate(items):
        matched = by_title.get(item["title"].strip().lower())
        if not matched and idx < len(data):
            matched = data[idx]
        url = str((matched or {}).get("url", "")).strip()
        enriched.append({
            "key": item["key"],
            "title": item["title"],
            "author": item.get("author", ""),
            "year": str((matched or {}).get("year", "")).strip(),
            "url": url,
        })
    return enriched


def main() -> None:
    args = parse_args()
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    output_dir = Path(args.output_dir) if args.output_dir else Path.cwd() / f"getbib-output-{timestamp}"
    output_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = output_dir / ".cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    if args.links_json:
        items = collect_items(args)
        enriched_items = load_links_json(Path(args.links_json), items)
        summary: dict = {"items": items, "mode": "agent-search", "links_json": args.links_json}
    else:
        items = collect_items(args)
        grok_dir = cache_dir / "grok_bib_links"
        grok_dir.mkdir(parents=True, exist_ok=True)

        link_results = []
        for index, item in enumerate(items, start=1):
            query = build_query(item)
            try:
                response = run_grok(query)
                row = {"key": item["key"], "query": query, "ok": True, "response": response}
            except Exception as error:
                row = {"key": item["key"], "query": query, "ok": False, "response": {"ok": False, "error": str(error)}}
            link_results.append(row)
            (grok_dir / f"{item['key']}.json").write_text(json.dumps({"item": item, **row}, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"[grok {index}/{len(items)}] {item['key']} {'ok' if row['ok'] else 'fail'}")

        render_link_doc(items, link_results, output_dir / "bib_link_candidates.md")
        summary = {"items": items, "link_results": link_results, "mode": args.mode}

        if args.mode != "both":
            (output_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
            if not args.keep_cache and cache_dir.exists():
                shutil.rmtree(cache_dir, ignore_errors=True)
            print(f"输出目录: {output_dir}")
            return

        enriched_items = []
        by_key = {row["key"]: row for row in link_results}
        for item in items:
            response = (by_key[item["key"]].get("response") or {})
            sources = response.get("sources") or []
            enriched_items.append({
                "key": item["key"],
                "title": item["title"],
                "author": item.get("author", ""),
                "year": "",
                "url": sources[0].get("url", "") if sources else "",
            })

    items_json = cache_dir / "playwright_items.json"
    items_json.write_text(json.dumps(enriched_items, ensure_ascii=False, indent=2), encoding="utf-8")
    out_bib = output_dir / "playwright_route.bib"
    out_json = cache_dir / "playwright_results.json"
    run_playwright(items_json, out_bib, out_json)
    summary["playwright_results_path"] = str(out_json)
    summary["output_bib"] = str(out_bib)

    (output_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    if not args.keep_cache and cache_dir.exists():
        shutil.rmtree(cache_dir, ignore_errors=True)

    print(f"输出目录: {output_dir}")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"[ERROR] {error}", file=sys.stderr)
        sys.exit(1)
