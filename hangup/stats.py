"""Turn raw runs into the published summary.

extra tokens = tokens the model wrote on this path - tokens written on the direct path when the
caller left at the same moment, in the same mode and by the same exit. A path "wastes" in a mode if
its median is WASTE_AT or more, and "sometimes" wastes if only its maximum is.
"""

import json
from pathlib import Path
from statistics import median

from hangup.model import TOKENS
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


def _cell(rows: list[dict], base: dict[tuple, int]) -> dict:
    extras = {}
    for row in rows:
        if row["error"] is None:
            extras.setdefault(row["exit"], []).append(row["tokens"] - base[_key(row)])
    pooled = [x for xs in extras.values() for x in xs]
    if not pooled:
        return {"n": 0, "failed": len(rows), "verdict": "invalid"}
    out = _spread(pooled)
    out["wasted_runs"] = sum(x >= WASTE_AT for x in pooled)
    out["ran_to_end"] = sum(r["tokens"] >= TOKENS for r in rows if r["error"] is None)
    out["failed"] = len(rows) - len(pooled)
    out["by_exit"] = {e: _spread(xs) for e, xs in sorted(extras.items())}
    high = out["max"] >= WASTE_AT
    out["verdict"] = "wastes" if out["median"] >= WASTE_AT else "sometimes" if high else "stops"
    return out


def _key(row: dict) -> tuple:
    return row["mode"], row["exit"], row["rep"]


def summarise(env: dict, records: list[dict]) -> dict:
    direct = next(r for r in records if r["kind"] == "direct")
    if direct["status"] != "scored":
        raise ValueError(f"direct path is invalid: {direct['reason']}")
    base = {_key(row): row["tokens"] for row in direct["runs"] if row["error"] is None}
    modes = list(dict.fromkeys(row["mode"] for row in direct["runs"]))
    paths = []
    for r in records:
        path = {k: r[k] for k in ("target", "label", "kind", "version", "status", "setting")}
        if r["status"] == "scored":
            path["modes"] = {
                m: _cell([x for x in r["runs"] if x["mode"] == m], base) for m in modes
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
        for m in modes
    }
    return {"env": env, "modes": modes, "gateways": counts, "paths": paths}


def dump(summary: dict) -> str:
    return json.dumps(summary, indent=2) + "\n"
