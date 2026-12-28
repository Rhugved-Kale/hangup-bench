"""Check saved results against the raw data and against the definitions in targets.py."""

from collections import Counter
from pathlib import Path

from hangup.client import EXITS
from hangup.model import TOKENS
from hangup.runner import MODES, leave_after
from hangup.stats import dump, load, summarise
from hangup.targets import ALL


def problems(folder: Path, min_gateways: int = 5, min_runs: int = 30) -> list[str]:
    bad = []
    env, records = load(folder)
    runs, starts = env["runs_per_cell"], env["starts"]
    if runs < min_runs:
        bad.append(f"runs per cell is {runs}, need {min_runs}")
    if missing := set(ALL) - {r["target"] for r in records}:
        bad.append(f"paths missing from the results: {', '.join(sorted(missing))}")
    summary = summarise(env, records)
    summary_file = folder / "summary.json"
    if not summary_file.exists() or summary_file.read_text() != dump(summary):
        bad.append("summary.json does not match the raw runs")
    for r in records:
        if r["status"] == "invalid":
            if not r.get("reason"):
                bad.append(f"{r['target']}: invalid without a reason")
            continue
        bad += [f"{r['target']}: {p}" for p in _record_problems(r, runs, starts)]
    scored = Counter(r["kind"] for r in records if r["status"] == "scored")
    if scored["gateway"] < min_gateways:
        bad.append(f"only {scored['gateway']} gateways scored, need {min_gateways}")
    for p in summary["paths"]:
        if p["kind"] in ("direct", "relay"):
            verdicts = {c["verdict"] for c in p.get("modes", {}).values()}
            if verdicts != {"stops"}:
                bad.append(
                    f"the {p['kind']} control must stop at once, got {verdicts or 'nothing'}"
                )
    return bad


def _record_problems(r: dict, runs: int, starts: int) -> list[str]:
    bad = []
    target = ALL[r["target"]]
    for field in ("version", "image", "setting", "kind", "label"):
        if r[field] != getattr(target, field):
            bad.append(f"{field} differs from targets.py: {r[field]!r}")
    good_controls = {
        (c["start"], c["stream"])
        for c in r["controls"]
        if (c["received"], c["written"], c["calls"]) == (TOKENS, TOKENS, 1)
    }
    if good_controls != {(s, x) for s in range(starts) for x in (False, True)}:
        bad.append("a full-reply control is missing or failed")
    want = Counter((m, e, i) for m in MODES for e in EXITS for i in range(runs))
    if Counter((x["mode"], x["exit"], x["rep"]) for x in r["runs"] if not x["error"]) != want:
        bad.append(f"not every mode and exit has exactly {runs} good runs")
    for x in r["runs"]:
        if x["error"] is None:
            name = f"{x['mode']}/{x['exit']}/{x['rep']}"
            bad += [f"{name}: {p}" for p in _run_problems(x, runs)]
    return bad


def _run_problems(x: dict, runs: int) -> list[str]:
    bad = []
    left = x["left_ms"]
    if (
        x["after_ms"] != round(leave_after(x["rep"], runs) * 1000)
        or abs(left - x["after_ms"]) > 100
    ):
        bad.append(f"the caller left at {left} ms, planned {x['after_ms']} ms")
    if not x["calls"]:
        bad.append("no model call")
    if any(c["stream"] != MODES[x["mode"]][0] for c in x["calls"]):
        bad.append("the gateway changed the stream flag")
    if x["calls"] and max(c["ended_ms"] for c in x["calls"]) < left - 5:
        bad.append("the model had stopped before the caller left")
    after = [t - left for c in x["calls"] for t in c["token_ms"]]
    # Saved times are rounded to 1 ms, so a token within 1 ms of the hang-up may count either way.
    low, high = sum(t > 1 for t in after), sum(t >= -1 for t in after)
    if not low <= x["tokens_after"] <= high:
        bad.append(f"tokens_after is {x['tokens_after']}, token times say {low} to {high}")
    return bad
