"""Turn raw runs into the published summary.

extra tokens = tokens the model wrote on this path - median tokens written on the direct path,
for the same mode and exit. A path "wastes" in a mode if its median is WASTE_AT or more, and
"sometimes" wastes if only its maximum is.
"""

import json
from pathlib import Path
from statistics import median

from hangup.targets import ALL

WASTE_AT = 10  # tokens; 0.5 s of writing, far above the 1-2 token timing noise


def load(folder: Path) -> tuple[dict, list[dict]]:
    env = json.loads((folder / "env.json").read_text())
    records = [
        json.loads((folder / f"{name}.json").read_text())
        for name in ALL
        if (folder / f"{name}.json").exists()
    ]
    return env, records


def _spread(values: list[float]) -> dict:
    return {"n": len(values), "median": median(values), "min": min(values), "max": max(values)}


def _cell(rows: list[dict], base: dict[str, float]) -> dict:
    extras = {}
    for row in rows:
        if row["error"] is None:
            extras.setdefault(row["exit"], []).append(row["tokens"] - base[row["exit"]])
    pooled = [x for xs in extras.values() for x in xs]
    if not pooled:
        return {"n": 0, "failed": len(rows), "verdict": "invalid"}
    out = _spread(pooled)
    out["wasted_runs"] = sum(x >= WASTE_AT for x in pooled)
    out["failed"] = len(rows) - len(pooled)
    out["by_exit"] = {e: _spread(xs) for e, xs in sorted(extras.items())}
    high = out["max"] >= WASTE_AT
    out["verdict"] = "wastes" if out["median"] >= WASTE_AT else "sometimes" if high else "stops"
    return out


def summarise(env: dict, records: list[dict]) -> dict:
    direct = next(r for r in records if r["kind"] == "direct")
    if direct["status"] != "scored":
        raise ValueError(f"direct path is invalid: {direct['reason']}")
    base: dict[str, dict[str, float]] = {}
    for row in direct["runs"]:
        base.setdefault(row["mode"], {}).setdefault(row["exit"], []).append(row["tokens"])
    base = {m: {e: median(v) for e, v in sorted(by.items())} for m, by in base.items()}
    paths = []
    for r in records:
        path = {k: r[k] for k in ("target", "label", "kind", "version", "status", "setting")}
        if r["status"] == "scored":
            path["modes"] = {
                m: _cell([x for x in r["runs"] if x["mode"] == m], base[m]) for m in base
            }
        else:
            path["reason"] = r["reason"]
        paths.append(path)
    gateways = [p for p in paths if p["kind"] == "gateway" and p["status"] == "scored"]
    counts = {
        m: {
            "wastes": sum(p["modes"][m]["verdict"] == "wastes" for p in gateways),
            "sometimes": sum(p["modes"][m]["verdict"] == "sometimes" for p in gateways),
            "scored": len(gateways),
        }
        for m in base
    }
    return {"env": env, "direct_tokens": base, "gateways": counts, "paths": paths}


def dump(summary: dict) -> str:
    return json.dumps(summary, indent=2) + "\n"
