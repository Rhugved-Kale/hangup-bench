"""Turn raw runs into the published summary.

extra tokens = tokens the model wrote after the caller left. Verdicts, per path and mode:

never stops         the whole reply was written in more than half of the runs
sometimes runs on   the whole reply was written in at least one run
stops late          never the whole reply, but LATE_AT or more extra tokens at least once
stops               fewer than LATE_AT extra tokens in every run
"""

import json
from pathlib import Path
from statistics import median

from hangup.model import TOKENS
from hangup.runner import MODES
from hangup.targets import ALL

LATE_AT = 3  # tokens. With no gateway a hang-up costs 0 or 1


def load(folder: Path) -> tuple[dict, list[dict]]:
    """Read the paths that env.json lists. Files left over from other runs are ignored."""
    env = json.loads((folder / "env.json").read_text())
    names = env.get("targets") or [n for n in ALL if (folder / f"{n}.json").exists()]
    return env, [json.loads((folder / f"{name}.json").read_text()) for name in names]


def _spread(values: list[int]) -> dict:
    return {"n": len(values), "median": median(values), "min": min(values), "max": max(values)}


def ran_to_end(row: dict) -> bool:
    counts = [len(c["token_ms"]) if "token_ms" in c else c["tokens"] for c in row["calls"]]
    return max(counts, default=0) >= TOKENS


def _cell(rows: list[dict]) -> dict:
    good = [r for r in rows if r["error"] is None]
    if not good:
        return {"n": 0, "failed": len(rows), "verdict": "not measured"}
    out = _spread([r["tokens_after"] for r in good])
    end = out["ran_to_end"] = sum(map(ran_to_end, good))
    out["failed"] = len(rows) - len(good)
    starts = sorted({r.get("start", 0) for r in good})
    out["median_by_start"] = [
        median(r["tokens_after"] for r in good if r.get("start", 0) == s) for s in starts
    ]
    if end > len(good) / 2:
        out["verdict"] = "never stops"
    elif end:
        out["verdict"] = "sometimes runs on"
    else:
        out["verdict"] = "stops late" if out["max"] >= LATE_AT else "stops"
    return out


def summarise(env: dict, records: list[dict]) -> dict:
    seen = {row["mode"] for r in records for row in r.get("runs", [])}
    modes = [m for m in MODES if m in seen]
    paths = []
    for r in records:
        path = {k: r[k] for k in ("target", "label", "kind", "version", "status", "setting")}
        if r["status"] == "scored":
            path["modes"] = {m: _cell([x for x in r["runs"] if x["mode"] == m]) for m in modes}
        else:
            path["reason"] = r["reason"]
        paths.append(path)
    gateways = [p for p in paths if p["kind"] == "gateway" and p["status"] == "scored"]
    counts = {
        m: {
            "never stops": sum(p["modes"][m]["verdict"] == "never stops" for p in gateways),
            "scored": len(gateways),
        }
        for m in modes
    }
    return {"env": env, "modes": modes, "gateways": counts, "paths": paths}


def dump(summary: dict) -> str:
    return json.dumps(summary, indent=2) + "\n"
