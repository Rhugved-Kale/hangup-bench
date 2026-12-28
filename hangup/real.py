"""Repeat a subset with a real engine, llama.cpp's server, in place of the fake model.

The engine reports its own progress: `/slots` shows how many tokens the current request has
decoded. It is polled until the engine goes idle, and the last value is the count.
"""

import asyncio
import json
import time
import urllib.request
from pathlib import Path
from statistics import median

import aiohttp

from hangup.client import EXITS, Endpoint, ask, hang_up
from hangup.runner import (
    MODEL_PORT,
    Invalid,
    container,
    docker,
    environment,
    leave_after,
    model_host,
    running,
)
from hangup.targets import ALL

OUT = Path("results/real")
IMAGE = (
    "ghcr.io/ggml-org/llama.cpp"
    "@sha256:997afcc08f53e946733e60c3677171103c47cd0d588b68375f30eca3978a5647"
)
MODEL_URL = (
    "https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/"
    "9217f5db79a29953eb74d5343926648285ec7e67/"
    "qwen2.5-0.5b-instruct-q4_k_m.gguf"
)
WASTERS = ("litellm", "kong", "portkey", "9router")  # as found with the fake model
STOPPERS = ("direct", "relay", "bifrost", "agentgateway", "litellm+fix")
PATHS = (*STOPPERS, *WASTERS)
REPS = 5
MAX_TOKENS = 600
PROMPT = "Count from 1 to 1000, one number per line, without stopping."
FIXED = ("--ignore-eos", "--temp", "0")  # every reply runs to MAX_TOKENS
NAME = "hangup-llama"


async def _slot(http: aiohttp.ClientSession) -> dict:
    async with http.get(f"http://{model_host()}:{MODEL_PORT}/slots") as r:
        slot = (await r.json())[0]
    nxt = slot.get("next_token") or {}
    nxt = nxt[0] if isinstance(nxt, list) else nxt
    return {
        "busy": slot["is_processing"],
        "task": slot.get("id_task"),
        "n": nxt.get("n_decoded", 0),
    }


async def _watch(http, before: dict, until: asyncio.Event) -> dict:
    """Follow the engine until it has been idle for a second after `until` is set."""
    peak, idle_since, samples = 0, None, []
    while True:
        now = await _slot(http)
        if now["busy"] and now["task"] != before["task"]:
            peak = max(peak, now["n"])
        samples.append((round(time.monotonic(), 3), now["n"], now["busy"]))
        if now["busy"] or not until.is_set():
            idle_since = None
        else:
            idle_since = idle_since or time.monotonic()
            if time.monotonic() - idle_since > 1.0:
                return {"tokens": peak, "samples": samples}
        await asyncio.sleep(0.02)


async def _measure(name: str, http) -> dict:
    target = ALL[name]
    async with running(target, OUT / ".work") as ep:
        ep = Endpoint(ep.base_url, ep.model, ep.api_key, ep.headers, MAX_TOKENS)
        rows = []
        for exit, rep in (("stay", 0), *((e, i) for e in EXITS for i in range(REPS))):
            before, left = await _slot(http), asyncio.Event()
            watch = asyncio.create_task(_watch(http, before, left))
            began = time.monotonic()
            if exit == "stay":
                await ask(ep, PROMPT, False)
                out_error, left_at = None, time.monotonic()
            else:
                out = await hang_up(ep, PROMPT, False, exit, leave_after(rep, REPS))
                out_error, left_at = out.error, out.left_at or time.monotonic()
            left.set()
            seen = await watch
            at_left = max((n for t, n, busy in seen["samples"] if busy and t <= left_at), default=0)
            busy_until = max((t for t, _, busy in seen["samples"] if busy), default=left_at)
            rows.append(
                {
                    "exit": exit,
                    "error": out_error,
                    "left_s": round(left_at - began, 3),
                    "tokens": seen["tokens"],
                    "tokens_at_hang_up": at_left,
                    "busy_after_s": round(max(0.0, busy_until - left_at), 3),
                }
            )
        print(f"{target.label}: {[r['tokens'] for r in rows]}", flush=True)
        return {"target": name, "label": target.label, "version": target.version, "runs": rows}


async def _run(model_file: Path) -> list[dict]:
    args = ["-p", f"{model_host()}:{MODEL_PORT}:8080", "-v", f"{model_file.resolve()}:/m.gguf"]
    args += [IMAGE, "-m", "/m.gguf", "--host", "0.0.0.0", "--port", "8080", "-np", "1"]
    args += ["-c", "2048", "-t", "4", "--slots", *FIXED]
    async with container(NAME, *args), aiohttp.ClientSession() as http:
        for _ in range(120):
            try:
                async with http.get(f"http://{model_host()}:{MODEL_PORT}/health") as r:
                    if r.status == 200:
                        break
            except aiohttp.ClientError:
                pass
            await asyncio.sleep(1)
        else:
            raise Invalid("llama.cpp server never became healthy")
        return [await _measure(name, http) for name in PATHS]


def summarise(raw: dict) -> dict:
    paths = []
    for p in raw["paths"]:
        hang_ups = [r for r in p["runs"] if r["exit"] != "stay" and r["error"] is None]
        left = [r for r in hang_ups if r["tokens_at_hang_up"]]  # 0: never reached the engine
        after = [r["tokens"] - r["tokens_at_hang_up"] for r in left]
        paths.append(
            {
                "target": p["target"],
                "label": p["label"],
                "n": len(left),
                "full_reply": next(r["tokens"] for r in p["runs"] if r["exit"] == "stay"),
                "median_after": median(after) if after else 0,
                "min_after": min(after, default=0),
                "max_after": max(after, default=0),
            }
        )
    by = {p["target"]: p for p in paths}
    # Confirmed only if every default waster runs far past the hang-up and every stopper does not.
    big = MAX_TOKENS // 4
    complete = all(p["n"] == REPS * len(EXITS) for p in paths)
    wastes = all(by[t]["min_after"] >= big for t in WASTERS)
    stops = all(by[t]["max_after"] < big for t in STOPPERS)
    return {
        "verdict": "confirmed" if complete and wastes and stops else "not confirmed",
        "paths": paths,
    }


def run() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    model_file = Path(".work") / MODEL_URL.rsplit("/", 1)[1]
    if not model_file.exists():
        model_file.parent.mkdir(exist_ok=True)
        print(f"downloading {MODEL_URL}")
        part = model_file.with_suffix(".part")
        urllib.request.urlretrieve(MODEL_URL, part)
        part.rename(model_file)
    docker("pull", "-q", IMAGE)
    paths = asyncio.run(_run(model_file))
    env = environment(REPS)
    raw = {
        "date": env["date"],
        "hardware": env["hardware"],
        "docker": env["docker"],
        "engine_image": IMAGE,
        "model": MODEL_URL,
        "max_tokens": MAX_TOKENS,
        "hang_up_window_s": env["hang_up_window_s"],
        "prompt": PROMPT,
        "engine_flags": list(FIXED),
        "paths": paths,
    }
    (OUT / "raw.json").write_text(json.dumps(raw, indent=1) + "\n")
    summary = summarise(raw)
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    return 0 if summary["verdict"] == "confirmed" else 1


def check() -> int:
    raw = json.loads((OUT / "raw.json").read_text())
    summary = summarise(raw)
    saved = json.loads((OUT / "summary.json").read_text())
    page = Path("site/index.html").read_text()
    confirmed = summary["verdict"] == "confirmed"
    wording = "Confirmed on a real engine" if confirmed else "Not confirmed on a real engine"
    current = all(p["version"] == ALL[p["target"]].version for p in raw["paths"])
    ok = summary == saved and wording in page and current
    print(
        f"real engine: {summary['verdict']}; page wording {'matches' if ok else 'does NOT match'}"
    )
    return 0 if ok else 1
