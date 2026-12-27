"""Check saved results: controls, run counts, pinned versions, and that the summary rebuilds."""

from collections import Counter
from pathlib import Path

from hangup.client import EXITS
from hangup.model import TOKENS
from hangup.stats import dump, load, summarise


def problems(folder: Path, min_gateways: int = 5, min_runs: int = 30) -> list[str]:
    bad = []
    env, records = load(folder)
    if env["runs_per_cell"] < min_runs:
        bad.append(f"runs per cell is {env['runs_per_cell']}, need {min_runs}")
    summary_file = folder / "summary.json"
    summary = summarise(env, records)
    if not summary_file.exists() or summary_file.read_text() != dump(summary):
        bad.append("summary.json does not match the raw runs")
    modes = summary["modes"]
    for r in records:
        name = r["target"]
        if r["status"] == "invalid":
            if not r.get("reason"):
                bad.append(f"{name}: invalid without a reason")
            continue
        bad += [f"{name}: {p}" for p in _record_problems(r, env["runs_per_cell"], modes)]
    kinds = Counter(r["kind"] for r in records if r["status"] == "scored")
    if not kinds["direct"] or not kinds["relay"]:
        bad.append("the direct path and the relay control must both be scored")
    if kinds["gateway"] < min_gateways:
        bad.append(f"only {kinds['gateway']} gateways scored, need {min_gateways}")
    for p in summary["paths"]:
        if p["kind"] == "relay" and p["status"] == "scored":
            for m, cell in p["modes"].items():
                if cell["verdict"] != "stops":
                    bad.append(f"relay control added tokens in {m}: Docker itself delays hang-ups")
    return bad


def _record_problems(r: dict, runs: int, modes: list[str]) -> list[str]:
    bad = []
    if r["kind"] != "direct" and not (r["version"] and "@sha256:" in r["image"]):
        bad.append("version or image digest missing")
    for name, c in r["controls"].items():
        if (c["received"], c["written"], c["calls"]) != (TOKENS, TOKENS, 1):
            bad.append(f"control {name} did not deliver the full reply: {c}")
    cells = Counter((x["mode"], x["exit"]) for x in r["runs"] if x["error"] is None)
    for m in modes:
        for e in EXITS:
            if cells[m, e] != runs:
                bad.append(f"{m}/{e} has {cells[m, e]} good runs, expected {runs}")
    for x in r["runs"]:
        if x["error"] is None and abs(x["left_s"] - x["after_s"]) > 0.1:
            bad.append(f"caller left late in {x['mode']}/{x['exit']}/{x['rep']}: {x['left_s']} s")
        if x["tokens"] != sum(c["tokens"] for c in x["calls"]):
            bad.append(f"token count mismatch in {x['mode']}/{x['exit']}/{x['rep']}")
        if x["error"] is None and not x["calls"]:
            bad.append(f"no model call in {x['mode']}/{x['exit']}/{x['rep']}")
    return bad
