"""Hang up on the very first requests after a container starts, many times over.

The main measurement warms every path up first. A gateway can stop cleanly once warm and still let
the first replies after a start run to the end, so paths that stop are also measured cold.
"""

import asyncio
import json
import shutil
from pathlib import Path

from hangup.runner import Invalid, docker, environment, fake_model, measure, write_record
from hangup.stats import ran_to_end
from hangup.targets import ALL

OUT = Path("results/restarts")
STARTS = 20
RUNS = 2  # per exit, so 6 hang-ups per start
PATHS = (
    "bifrost",
    "higress",
    "agentgateway",
    "omniroute",
    "freellmapi",
    "cliproxyapi",
    "magpie",
    "claude-code-router",
    "gpt-load",
    "plano",
    "axonhub",
    "litellm+fix",
    "kong+fix",
    "apisix+fix",
)


async def _run(names) -> None:
    async with fake_model() as model:
        for name in names:
            starts = []
            for _ in range(STARTS):
                work = OUT / ".work"
                r = await measure(model, ALL[name], ["non-streaming"], RUNS, work, warm=False)
                starts.append({k: r[k] for k in ("status", "reason", "runs") if k in r})
            fields = {k: getattr(ALL[name], k) for k in ("label", "version", "image")}
            record = {"target": name, **fields, "starts": starts}
            write_record(OUT / f"{name}.json", record)
            print(ALL[name].label, _summary(record), flush=True)


def _summary(record: dict) -> dict:
    good = [s["runs"] for s in record["starts"] if s["status"] == "scored"]
    ends = [[ran_to_end(r) for r in runs if r["error"] is None] for runs in good]
    return {
        "target": record["target"],
        "label": record["label"],
        "version": record["version"],
        "image": record["image"],
        "starts": len(good),
        "starts_that_ran_on": sum(any(x) for x in ends),
        "runs": sum(len(x) for x in ends),
        "runs_that_ran_on": sum(sum(x) for x in ends),
    }


def summarise() -> dict:
    paths = {n: _summary(json.loads((OUT / f"{n}.json").read_text())) for n in PATHS}
    return {"env": json.loads((OUT / "env.json").read_text()), "paths": paths}


def run(names=PATHS) -> int:
    if unknown := set(names) - set(ALL):
        raise Invalid(f"unknown targets: {', '.join(sorted(unknown))}")
    docker("version")
    OUT.mkdir(parents=True, exist_ok=True)
    asyncio.run(_run(names))
    shutil.rmtree(OUT / ".work", ignore_errors=True)
    env = environment(RUNS) | {"starts": STARTS, "warm_up_requests": 0}
    (OUT / "env.json").write_text(json.dumps(env, indent=2) + "\n")
    (OUT / "summary.json").write_text(json.dumps(summarise(), indent=2) + "\n")
    return check()


def check() -> int:
    s = summarise()
    bad = [n for n, p in s["paths"].items() if (p["starts"], p["runs"]) != (STARTS, 6 * STARTS)]
    bad += [f"{n}: image changed" for n, p in s["paths"].items() if p["image"] != ALL[n].image]
    if json.loads((OUT / "summary.json").read_text()) != s:
        bad.append("summary.json is stale")
    print(f"FAIL restarts: {bad}" if bad else f"OK restarts: {STARTS} cold starts per path")
    return 1 if bad else 0
