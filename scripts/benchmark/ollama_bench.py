"""Benchmark local Ollama models on this machine for Syrion's model selection.

Standard library only. Talks to Ollama on 127.0.0.1 and reads VRAM via nvidia-smi.

For each model and context size it measures: load time, VRAM/CPU split, time to first
token, generation and prompt-processing speed. At one context size it also runs small
capability checks (structured JSON output, tool calling, simple reasoning).

Usage:
    python scripts/benchmark/ollama_bench.py [model ...] [--ctx 4096,8192,16384]

Writes raw results to scripts/benchmark/raw/<timestamp>.json (git-ignored) and prints a
Markdown summary to stdout.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

OLLAMA = "http://127.0.0.1:11434"
DEFAULT_MODELS = ["qwen3:4b", "gemma3:4b", "qwen3:8b", "llama3.1:8b"]
DEFAULT_CTX = [4096, 8192, 16384]
CAPABILITY_CTX = 8192
REQUEST_TIMEOUT_S = 600

SHORT_PROMPT = (
    "In about 150 words, explain what a permission gateway is in a personal AI "
    "assistant and why every tool call should need user approval."
)

# Deterministic ~2,500-token document for prompt-processing speed.
_PARAGRAPH = (
    "Syrion is a local-first personal assistant. Its runtime runs on a Windows PC and "
    "talks to a local model server. Every action an agent proposes is turned into an "
    "operation request, shown to the owner on an approval card, and executed only after "
    "a passkey signature is verified. The relay on shared hosting only carries encrypted "
    "envelopes and cannot authorize anything. "
)
LONG_DOCUMENT = "\n\n".join(f"Section {i + 1}. {_PARAGRAPH}" for i in range(36))
LONG_PROMPT = f"{LONG_DOCUMENT}\n\nSummarize the document above in exactly 5 bullet points."

TASK_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "priority": {"type": "string", "enum": ["low", "medium", "high"]},
        "due_date": {"type": "string"},
    },
    "required": ["title", "priority", "due_date"],
}
TASK_PROMPT = (
    "Extract the task as JSON with title, priority (low/medium/high) and due_date "
    "(YYYY-MM-DD). Text: 'Finish the Syrion threat model by Friday 2026-12-04, it is urgent.'"
)

WEATHER_TOOL = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Get the current weather for a city.",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string", "description": "City name"}},
            "required": ["city"],
        },
    },
}

REASONING_PROMPT = (
    "A shop sells pens at 3 for $2. How many dollars do 12 pens cost? "
    "Reply with only the number."
)


# --------------------------------------------------------------------------- helpers


def _post(path: str, body: dict) -> dict:
    req = urllib.request.Request(
        OLLAMA + path,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_S) as resp:
        return json.loads(resp.read())


def _get(path: str) -> dict:
    with urllib.request.urlopen(OLLAMA + path, timeout=30) as resp:
        return json.loads(resp.read())


def _http_error_text(err: urllib.error.HTTPError) -> str:
    try:
        return json.loads(err.read()).get("error", str(err))
    except Exception:  # noqa: BLE001 - best-effort error text
        return str(err)


def vram_used_mib() -> int | None:
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=15, check=True,
        ).stdout
        return int(out.strip().splitlines()[0])
    except Exception:  # noqa: BLE001 - VRAM reading is optional
        return None


def unload_all() -> None:
    for m in _get("/api/ps").get("models", []):
        _post("/api/generate", {"model": m["name"], "keep_alive": 0})
    for _ in range(30):
        if not _get("/api/ps").get("models"):
            return
        time.sleep(1)


def chat(model: str, messages: list, num_ctx: int, *, stream: bool = False,
         num_predict: int = 256, extra: dict | None = None, think: bool | None = False) -> dict:
    """Call /api/chat. Streams when asked, measuring time to first content token."""
    body: dict = {
        "model": model,
        "messages": messages,
        "stream": stream,
        "options": {"num_ctx": num_ctx, "num_predict": num_predict, "temperature": 0},
        "keep_alive": "5m",
    }
    if think is not None:
        body["think"] = think
    if extra:
        body.update(extra)

    try:
        if not stream:
            return _post("/api/chat", body)
        req = urllib.request.Request(
            OLLAMA + "/api/chat",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        start = time.perf_counter()
        ttft = None
        text = []
        final: dict = {}
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_S) as resp:
            for line in resp:
                if not line.strip():
                    continue
                chunk = json.loads(line)
                piece = chunk.get("message", {}).get("content", "")
                if piece and ttft is None:
                    ttft = time.perf_counter() - start
                text.append(piece)
                if chunk.get("done"):
                    final = chunk
        final["ttft_s"] = ttft
        final["text"] = "".join(text)
        return final
    except urllib.error.HTTPError as err:
        msg = _http_error_text(err)
        # Models without a thinking mode may reject the "think" field: retry without it.
        if think is not None and "think" in msg.lower():
            return chat(model, messages, num_ctx, stream=stream, num_predict=num_predict,
                        extra=extra, think=None)
        return {"error": msg}


def tok_per_s(count: int | None, duration_ns: int | None) -> float | None:
    if not count or not duration_ns:
        return None
    return round(count / (duration_ns / 1e9), 1)


# --------------------------------------------------------------------------- benchmark


def bench_speed(model: str, num_ctx: int) -> dict:
    unload_all()
    idle_vram = vram_used_mib()

    t0 = time.perf_counter()
    warm = chat(model, [{"role": "user", "content": "Say OK."}], num_ctx, num_predict=4)
    load_s = round(time.perf_counter() - t0, 2)
    if "error" in warm:
        return {"model": model, "num_ctx": num_ctx, "error": warm["error"]}

    ps = next((m for m in _get("/api/ps").get("models", []) if m["name"] == model), {})
    size = ps.get("size") or 0
    size_vram = ps.get("size_vram") or 0
    loaded_vram = vram_used_mib()

    short = chat(model, [{"role": "user", "content": SHORT_PROMPT}], num_ctx,
                 stream=True, num_predict=300)
    long = chat(model, [{"role": "user", "content": LONG_PROMPT}], num_ctx,
                stream=True, num_predict=200)

    return {
        "model": model,
        "num_ctx": num_ctx,
        "load_s": load_s,
        "model_mem_gib": round(size / 2**30, 2),
        "gpu_pct": round(100 * size_vram / size) if size else None,
        "vram_idle_mib": idle_vram,
        "vram_loaded_mib": loaded_vram,
        "short_ttft_s": round(short["ttft_s"], 2) if short.get("ttft_s") else None,
        "gen_tok_s": tok_per_s(short.get("eval_count"), short.get("eval_duration")),
        "long_prompt_tokens": long.get("prompt_eval_count"),
        "prompt_tok_s": tok_per_s(long.get("prompt_eval_count"), long.get("prompt_eval_duration")),
        "long_ttft_s": round(long["ttft_s"], 2) if long.get("ttft_s") else None,
        "errors": [r["error"] for r in (short, long) if "error" in r],
    }


def bench_capabilities(model: str, num_ctx: int) -> dict:
    result: dict = {"model": model}

    # Structured output
    r = chat(model, [{"role": "user", "content": TASK_PROMPT}], num_ctx,
             num_predict=200, extra={"format": TASK_SCHEMA})
    if "error" in r:
        result["json"] = f"error: {r['error']}"
    else:
        try:
            data = json.loads(r["message"]["content"])
            ok = (data.get("priority") == "high" and data.get("due_date") == "2026-12-04"
                  and bool(data.get("title")))
            result["json"] = "pass" if ok else f"wrong: {data}"
        except (json.JSONDecodeError, KeyError) as exc:
            result["json"] = f"invalid: {exc}"

    # Tool calling
    r = chat(model, [{"role": "user", "content": "What is the weather in Ottawa right now?"}],
             num_ctx, num_predict=200, extra={"tools": [WEATHER_TOOL]})
    if "error" in r:
        result["tools"] = "unsupported" if "tool" in r["error"].lower() else f"error: {r['error']}"
    else:
        calls = r.get("message", {}).get("tool_calls") or []
        ok = any(c.get("function", {}).get("name") == "get_weather"
                 and "ottawa" in json.dumps(c.get("function", {}).get("arguments", {})).lower()
                 for c in calls)
        result["tools"] = "pass" if ok else "no tool call"

    # Simple reasoning
    r = chat(model, [{"role": "user", "content": REASONING_PROMPT}], num_ctx, num_predict=50)
    answer = r.get("message", {}).get("content", "").strip() if "error" not in r else r["error"]
    result["reasoning"] = "pass" if answer.strip("$ .") == "8" else f"got: {answer[:40]!r}"
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("models", nargs="*", default=DEFAULT_MODELS)
    parser.add_argument("--ctx", default=",".join(map(str, DEFAULT_CTX)))
    args = parser.parse_args()
    ctx_sizes = [int(c) for c in args.ctx.split(",")]

    try:
        version = _get("/api/version")["version"]
    except Exception as exc:  # noqa: BLE001
        print(f"Ollama is not reachable at {OLLAMA}: {exc}", file=sys.stderr)
        return 1

    installed = {m["name"] for m in _get("/api/tags").get("models", [])}
    models = [m for m in args.models if m in installed]
    for missing in sorted(set(args.models) - installed):
        print(f"skipping {missing}: not installed", file=sys.stderr)

    speed, caps = [], []
    for model in models:
        for num_ctx in ctx_sizes:
            print(f"speed  {model} ctx={num_ctx} ...", file=sys.stderr, flush=True)
            speed.append(bench_speed(model, num_ctx))
        print(f"checks {model} ...", file=sys.stderr, flush=True)
        caps.append(bench_capabilities(model, CAPABILITY_CTX))
    unload_all()

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    raw_dir = Path(__file__).parent / "raw"
    raw_dir.mkdir(exist_ok=True)
    raw = {"ollama": version, "timestamp": stamp, "speed": speed, "capabilities": caps}
    (raw_dir / f"{stamp}.json").write_text(json.dumps(raw, indent=2), encoding="utf-8")

    print(f"Ollama {version} - {stamp}\n")
    print("| Model | ctx | Load s | Mem GiB | On GPU | VRAM idle->loaded MiB | TTFT s | Gen tok/s "
          "| Prompt tok/s |")
    print("|---|---|---|---|---|---|---|---|---|")
    for s in speed:
        if "error" in s:
            print(f"| {s['model']} | {s['num_ctx']} | error: {s['error']} ||||||| ")
            continue
        print(f"| {s['model']} | {s['num_ctx']} | {s['load_s']} | {s['model_mem_gib']} "
              f"| {s['gpu_pct']}% | {s['vram_idle_mib']}->{s['vram_loaded_mib']}"
              f"| {s['short_ttft_s']} | {s['gen_tok_s']} | {s['prompt_tok_s']} |")
    print("\n| Model | JSON schema | Tool call | Reasoning |")
    print("|---|---|---|---|")
    for c in caps:
        print(f"| {c['model']} | {c['json']} | {c['tools']} | {c['reasoning']} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
