"""Start a path many times and hang up right away each time.

One long run measures one start of a container. A setting can look perfect there and still let the
first replies after a start run to the end, so paths that stop are measured across fresh starts.
"""

import asyncio
import json
import sys
from pathlib import Path

from hangup.model import TOKENS, FakeModel
from hangup.runner import MODEL_PORT, environment, measure
from hangup.targets import ALL

OUT = Path("results/restarts")
STARTS = 10
RUNS = 2  # per exit, so 6 hang-ups per start, all at once
PATHS = (
    "bifrost",
    "higress",
    "agentgateway",
    "omniroute",
    "freellmapi",
    "cliproxyapi",
    "gpt-load",
    "plano",
    "axonhub",
    "litellm+fix",
    "kong+fix",
    "apisix+fix",
)


async def _run(paths: tuple[str, ...]) -> None:
    model = FakeModel()
    await model.start("127.0.0.1" if sys.platform == "darwin" else "0.0.0.0", MODEL_PORT)
    try:
        for name in paths:
            starts = []
            for _ in range(STARTS):
                r = await measure(model, ALL[name], ["non-streaming"], RUNS, OUT / ".work")
                starts.append({k: r[k] for k in ("status", "reason", "runs") if k in r})
            record = {"target": name, "label": ALL[name].label, "starts": starts}
            text = json.dumps(record, separators=(",", ":")).replace('{"mode"', '\n{"mode"')
            (OUT / f"{name}.json").write_text(text + "\n")
            print(ALL[name].label, _summary(record), flush=True)
    finally:
        await model.stop()


def _summary(record: dict) -> dict:
    good = [s["runs"] for s in record["starts"] if s["status"] == "scored"]
    leaks = [[r["tokens"] >= TOKENS for r in runs if r["error"] is None] for runs in good]
    return {
        "target": record["target"],
        "label": record["label"],
        "starts": len(good),
        "failed_starts": len(record["starts"]) - len(good),
        "starts_that_leaked": sum(any(x) for x in leaks),
        "runs": sum(len(x) for x in leaks),
        "runs_that_leaked": sum(sum(x) for x in leaks),
    }


def summarise() -> dict:
    paths = {n: _summary(json.loads((OUT / f"{n}.json").read_text())) for n in PATHS}
    return {"env": json.loads((OUT / "env.json").read_text()), "paths": paths}


def run() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "env.json").write_text(json.dumps(environment(RUNS), indent=2) + "\n")
    asyncio.run(_run(PATHS))
    (OUT / "summary.json").write_text(json.dumps(summarise(), indent=2) + "\n")
    return 0


def check() -> int:
    s = summarise()
    bad = [n for n, p in s["paths"].items() if p["starts"] != STARTS or p["runs"] != 6 * STARTS]
    if json.loads((OUT / "summary.json").read_text()) != s:
        bad.append("summary.json is stale")
    print(f"FAIL restarts: {bad}" if bad else f"OK restarts: {STARTS} fresh starts per path")
    return 1 if bad else 0
