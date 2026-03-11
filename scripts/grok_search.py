import argparse
import json
import os
import re
import subprocess
import sys
import time
from typing import Any


def _compact_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=False)


def _skill_root() -> str:
    return os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))


def _load_config() -> dict[str, Any]:
    path = os.path.join(_skill_root(), "config.json")
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            value = json.load(f)
    except FileNotFoundError:
        sys.stderr.write(f"Config not found: {path}\n")
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"config.json must be a JSON object: {path}")
    return value


def _normalize_base_url(base_url: str) -> str:
    base_url = base_url.strip().rstrip("/")
    if base_url.endswith("/v1"):
        return base_url[: -len("/v1")]
    return base_url


def _strip_think_tags(text: str) -> str:
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()


def _coerce_json_object(text: str) -> dict[str, Any] | None:
    text = _strip_think_tags(text).strip()
    if not text:
        return None
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        value = json.loads(text[start : end + 1])
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        return None


def _extract_urls(text: str) -> list[str]:
    urls = re.findall(r"https?://[^\s)\]}>\"']+", text)
    seen: set[str] = set()
    out: list[str] = []
    for url in urls:
        url = url.rstrip(".,;:!?'\"")
        if url and url not in seen:
            seen.add(url)
            out.append(url)
    return out


def _parse_json_object(raw: str, *, label: str) -> dict[str, Any]:
    raw = raw.strip()
    if not raw:
        return {}
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object")
    return value


def _parse_sse_response(raw: str, *, model: str) -> dict[str, Any]:
    content_parts: list[str] = []
    usage: dict[str, Any] = {}
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        payload = line[len("data:"):].strip()
        if payload == "[DONE]":
            break
        try:
            chunk = json.loads(payload)
        except json.JSONDecodeError:
            continue
        if "usage" in chunk and chunk["usage"]:
            usage = chunk["usage"]
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            if "content" in delta and delta["content"]:
                content_parts.append(delta["content"])
    return {
        "choices": [{"message": {"role": "assistant", "content": "".join(content_parts)}}],
        "model": model,
        "usage": usage,
    }


def _request_chat_completions(
    *,
    base_url: str,
    api_key: str,
    model: str,
    query: str,
    context: list[dict[str, str]],
    timeout_seconds: float,
    extra_headers: dict[str, Any],
    extra_body: dict[str, Any],
) -> dict[str, Any]:
    url = f"{_normalize_base_url(base_url)}/v1/chat/completions"

    system = (
        "你是一个联网研究助手。回答时请使用实时网络搜索/浏览。"
        "仅返回一个 JSON 对象，包含以下键："
        "content（字符串，综合答案）、sources（数组，每个元素包含 url/title/snippet）。"
        "保持内容简洁，基于证据。"
    )

    messages: list[dict[str, str]] = [{"role": "system", "content": system}]
    messages.extend(context)
    messages.append({"role": "user", "content": query})

    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": 0.2,
        "stream": False,
    }
    body.update(extra_body)

    cmd: list[str] = [
        "curl", "-s", "-S",
        "--max-time", str(int(timeout_seconds)),
        "-X", "POST", url,
        "-H", "Content-Type: application/json",
        "-H", f"Authorization: Bearer {api_key}",
    ]
    for key, value in extra_headers.items():
        cmd.extend(["-H", f"{key}: {value}"])
    cmd.extend(["-d", _compact_json(body)])

    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_seconds + 10)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"curl exited with code {result.returncode}")

    raw = result.stdout
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return _parse_sse_response(raw, model=model)


def main() -> int:
    parser = argparse.ArgumentParser(description="Web research via OpenAI-compatible Grok endpoint.")
    parser.add_argument("--query", required=True, help="Search query / research task.")
    parser.add_argument("--context", default="", help="JSON array of previous messages for multi-turn conversation.")
    parser.add_argument("--extra-body-json", default="", help="Extra JSON object merged into request body.")
    parser.add_argument("--extra-headers-json", default="", help="Extra JSON object merged into request headers.")
    args = parser.parse_args()

    config_path = os.path.join(_skill_root(), "config.json")
    try:
        config = _load_config()
    except Exception as e:
        sys.stderr.write(f"Invalid config: {e}\n")
        return 2

    base_url = str(config.get("base_url") or "").strip()
    api_key = str(config.get("api_key") or "").strip()
    model = str(config.get("model") or "").strip() or "grok-2-latest"
    timeout_seconds = float(config.get("timeout_seconds") or 0) or 60.0

    if not base_url:
        sys.stderr.write(f"Missing base_url in {config_path}\n")
        return 2

    if not api_key:
        sys.stderr.write(f"Missing api_key in {config_path}\n")
        return 2

    context: list[dict[str, str]] = []
    if args.context.strip():
        try:
            parsed_context = json.loads(args.context)
            if not isinstance(parsed_context, list):
                sys.stderr.write("--context must be a JSON array\n")
                return 2
            context = parsed_context
        except json.JSONDecodeError as e:
            sys.stderr.write(f"Invalid --context JSON: {e}\n")
            return 2

    try:
        extra_body: dict[str, Any] = {}
        cfg_extra_body = config.get("extra_body")
        if isinstance(cfg_extra_body, dict):
            extra_body.update(cfg_extra_body)
        extra_body.update(_parse_json_object(args.extra_body_json, label="--extra-body-json"))

        extra_headers: dict[str, Any] = {}
        cfg_extra_headers = config.get("extra_headers")
        if isinstance(cfg_extra_headers, dict):
            extra_headers.update(cfg_extra_headers)
        extra_headers.update(_parse_json_object(args.extra_headers_json, label="--extra-headers-json"))
    except Exception as e:
        sys.stderr.write(f"Invalid JSON: {e}\n")
        return 2

    started = time.time()
    try:
        resp = _request_chat_completions(
            base_url=base_url,
            api_key=api_key,
            model=model,
            query=args.query,
            context=context,
            timeout_seconds=timeout_seconds,
            extra_headers=extra_headers,
            extra_body=extra_body,
        )
    except Exception as e:
        out = {
            "ok": False,
            "error": "request_failed",
            "detail": str(e),
            "config_path": config_path,
            "base_url": base_url,
            "model": model,
            "elapsed_ms": int((time.time() - started) * 1000),
        }
        sys.stdout.write(_compact_json(out))
        return 1

    message = ""
    try:
        choice0 = (resp.get("choices") or [{}])[0]
        msg = choice0.get("message") or {}
        message = msg.get("content") or ""
    except Exception:
        message = ""

    parsed = _coerce_json_object(message)
    sources: list[dict[str, Any]] = []
    content = ""
    raw = ""

    if parsed is not None:
        content = str(parsed.get("content") or "")
        src = parsed.get("sources")
        if isinstance(src, list):
            for item in src:
                if isinstance(item, dict) and item.get("url"):
                    sources.append(
                        {
                            "url": str(item.get("url")),
                            "title": str(item.get("title") or ""),
                            "snippet": str(item.get("snippet") or ""),
                        }
                    )
        if not sources:
            for url in _extract_urls(content):
                sources.append({"url": url, "title": "", "snippet": ""})
    else:
        raw = message
        for url in _extract_urls(message):
            sources.append({"url": url, "title": "", "snippet": ""})

    out = {
        "ok": True,
        "query": args.query,
        "config_path": config_path,
        "base_url": base_url,
        "model": resp.get("model") or model,
        "content": content,
        "sources": sources,
        "raw": raw,
        "usage": resp.get("usage") or {},
        "elapsed_ms": int((time.time() - started) * 1000),
    }
    sys.stdout.write(_compact_json(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
