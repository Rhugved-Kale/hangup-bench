"""Command line: hangup run | quick | verify | site | kill-test | real | restarts"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from hangup import real, restarts, site
from hangup.runner import MODES, Invalid, run_all
from hangup.stats import dump, load, summarise
from hangup.targets import ALL, DIRECT, GATEWAYS, RELAY
from hangup.verify import problems

MAIN = Path("results/main")
CUSTOM = Path(".work/custom")
KILL = Path("results/kill-test")
QUICK = ("direct", "portkey", "agentgateway")  # one that wastes, one that stops, small images


def table(summary: dict) -> str:
    modes = summary["modes"]
    lines = [f"{'tokens after leaving, median (range)':38}" + "".join(f"{m:>18}" for m in modes)]
    for p in summary["paths"]:
        cells = [f"  {p['reason'][:70]}"] if p["status"] == "invalid" else []
        for m in modes if not cells else ():
            c = p["modes"][m]
            cells.append(f"{c['median']:g} ({c['min']} to {c['max']})" if c["n"] else "failed")
        lines.append(f"{p['label']:38}" + "".join(f"{c:>18}" for c in cells))
    return "\n".join(lines)


def _measure(targets, modes, runs: int, out: Path, starts: int = 1) -> dict:
    asyncio.run(run_all(targets, modes, runs, out, starts))
    summary = summarise(*load(out))
    (out / "summary.json").write_text(dump(summary))
    print("\n" + table(summary))
    return summary


def cmd_run(args) -> int:
    names = args.targets.split(",") if args.targets else list(ALL)
    if unknown := [n for n in names if n not in ALL]:
        print(f"unknown targets: {', '.join(unknown)}\nknown: {', '.join(ALL)}")
        return 2
    if "direct" not in names:
        names.insert(0, "direct")
    out = args.out or (
        CUSTOM if args.targets else MAIN
    )  # a partial run never replaces the full one
    summary = _measure([ALL[n] for n in names], list(MODES), args.runs, out, args.starts)
    print(f"\nsaved in {out}")
    scored = [p for p in summary["paths"] if p["status"] == "scored"]
    # A full run must score 5 gateways. A chosen subset must score everything it asked for.
    if args.targets:
        return 0 if len(scored) == len(names) else 1
    return 0 if sum(p["kind"] == "gateway" for p in scored) >= 5 else 1


def cmd_quick(args) -> int:
    summary = _measure([ALL[n] for n in QUICK], list(MODES)[:2], 3, args.out)
    verdicts = {
        p["target"]: p["modes"]["non-streaming"]["verdict"]
        if p["status"] == "scored"
        else "not measured"
        for p in summary["paths"]
    }
    ok = verdicts == {"direct": "stops", "portkey": "never stops", "agentgateway": "stops"}
    print(f"\nMain effect {'reproduced' if ok else 'NOT reproduced'}: {verdicts}")
    return 0 if ok else 1


def cmd_verify(args) -> int:
    bad = problems(args.out, min_runs=args.min_runs)
    print("\n".join(f"FAIL {b}" for b in bad) or f"OK {args.out}: all checks passed")
    return 1 if bad else 0


def cmd_kill_test(args) -> int:
    folder = KILL / "hangup"
    if not args.check:  # measured again elsewhere; the recorded evidence stays as it was
        folder = Path(".work/kill-test")
        _measure([DIRECT, RELAY, *GATEWAYS], ["non-streaming"], 3, folder)
    summary = summarise(*load(folder))
    count = summary["gateways"]["non-streaming"]
    art = json.loads((KILL / "hangup-prior-art.json").read_text())
    covered = max(len(s["gateways_non_streaming"]) for s in art["sources"])
    go = count["never stops"] >= 2 and count["scored"] >= 5 and covered < 5
    print(
        f"{count['never stops']} of {count['scored']} gateways waste tokens (need 2 of 5 or more)"
    )
    print(f"widest published non-streaming comparison: {covered} gateways (must be under 5)")
    print("continue" if go else "switch")
    return 0 if go else 1


def cmd_site(args) -> int:
    return site.check() if args.check else site.build()


def cmd_real(args) -> int:
    return real.check() if args.check else real.run()


def cmd_restarts(args) -> int:
    return restarts.check() if args.check else restarts.run()


def main() -> None:
    parser = argparse.ArgumentParser(prog="hangup", description=__doc__)
    sub = parser.add_subparsers(required=True)

    def add(name: str, fn, text: str):
        p = sub.add_parser(name, help=text)
        p.set_defaults(fn=fn)
        return p

    p = add("run", cmd_run, "measure every path and save raw results")
    p.add_argument("--targets", help="comma-separated names, default all")
    p.add_argument("--runs", type=int, default=30, help="runs per mode and exit (default 30)")
    p.add_argument("--starts", type=int, default=3, help="container starts to spread them over")
    p.add_argument("--out", type=Path, help=f"default {MAIN}, or {CUSTOM} with --targets")
    p = add("quick", cmd_quick, "reproduce the main effect with two small gateways")
    p.add_argument("--out", type=Path, default=Path(".work/quick"))
    p = add("verify", cmd_verify, "check saved results")
    p.add_argument("--out", type=Path, default=MAIN)
    p.add_argument("--min-runs", type=int, default=30)
    for name, fn, text in (
        ("kill-test", cmd_kill_test, "is the effect real and unpublished?"),
        ("site", cmd_site, "build the results page and README tables"),
        ("real", cmd_real, "repeat a subset against a real llama.cpp server"),
        ("restarts", cmd_restarts, "measure paths that stop across many fresh starts"),
    ):
        add(name, fn, text).add_argument("--check", action="store_true", help="only check files")
    args = parser.parse_args()
    try:
        sys.exit(args.fn(args))
    except Invalid as e:
        sys.exit(f"cannot measure: {e}")
