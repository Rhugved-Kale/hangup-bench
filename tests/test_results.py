import asyncio
import json

import pytest
from aiohttp import web

from hangup import cli, real, restarts, runner, site
from hangup.client import EXITS, Endpoint, hang_up
from hangup.model import FakeModel
from hangup.runner import MODES, NEVER_REACHED, Invalid, leave_after
from hangup.stats import dump, load, summarise
from hangup.targets import ALL, DIRECT, FIXES
from hangup.verify import problems

STARTS, RUNS = 1, 3


def row(mode, exit, rep, runs, total):
    """A run where the model writes `total` tokens, one every 50 ms."""
    left = round(leave_after(rep, runs) * 1000)
    times = [50 * (i + 1) + 5 for i in range(total)]
    call = {
        "stream": MODES[mode][0],
        "started_ms": 5,
        "ended_ms": max(left, times[-1]),
        "aborted": True,
    }
    return {
        "start": 0,
        "mode": mode,
        "exit": exit,
        "rep": rep,
        "after_ms": left,
        "left_ms": left,
        "error": None,
        "tokens_after": sum(t > left for t in times),
        "calls": [{**call, "token_ms": times}],
        "tries": 1,
    }


def record(name, total=None, runs=RUNS):
    """total(rep) is the number of tokens written. By default the model stops at the hang-up."""
    total = total or (lambda rep: int(leave_after(rep, runs) * 1000 // 50) - 1)
    t = ALL[name]
    ctl = {"start": 0, "received": 100, "written": 100, "calls": 1}
    rows = [row(m, e, i, runs, total(i)) for m in MODES for e in EXITS for i in range(runs)]
    fields = ("label", "kind", "version", "image", "setting")
    return {
        "target": name,
        **{f: getattr(t, f) for f in fields},
        "status": "scored",
        "controls": [{**ctl, "stream": False}, {**ctl, "stream": True}],
        "runs": rows,
    }


def save(folder, records):
    env = {"runs_per_cell": RUNS, "starts": STARTS, "targets": [r["target"] for r in records]}
    (folder / "env.json").write_text(json.dumps(env))
    for r in records:
        (folder / f"{r['target']}.json").write_text(json.dumps(r))
    (folder / "summary.json").write_text(dump(summarise(*load(folder))))


def test_verdicts(tmp_path):
    late = record("bifrost", lambda rep: 30)
    save(
        tmp_path,
        [
            record("direct"),
            record("litellm", lambda rep: 100),
            record("kong", lambda rep: 100 if rep == 0 else 21),
            late,
        ],
    )
    s = summarise(*load(tmp_path))
    got = {p["target"]: p["modes"]["non-streaming"]["verdict"] for p in s["paths"]}
    assert got == {
        "direct": "stops",
        "litellm": "never stops",
        "kong": "sometimes runs on",
        "bifrost": "stops late",
    }
    assert s["gateways"]["non-streaming"] == {"never stops": 1, "scored": 3}


def test_files_left_over_from_another_run_are_ignored(tmp_path):
    save(tmp_path, [record("direct"), record("kong")])
    (tmp_path / "litellm.json").write_text(json.dumps(record("litellm")))
    assert [r["target"] for r in load(tmp_path)[1]] == ["direct", "kong"]


def test_verify_accepts_a_good_set(tmp_path):
    save(tmp_path, [record(n) for n in ALL])
    assert problems(tmp_path, min_runs=RUNS) == []


def _slow_start(r):
    for x in r["kong"]["runs"]:
        x["calls"][0]["token_ms"] = [t + 5000 for t in x["calls"][0]["token_ms"]]


def _died_early(r):
    for x in r["litellm"]["runs"]:
        x["tokens_after"] = 0
        x["calls"][0] |= {"token_ms": [50, 100, 150], "ended_ms": 150}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda r: r["kong"]["runs"].pop(), "good runs"),
        (lambda r: r["kong"]["runs"][0].update(error="boom"), "good runs"),
        (lambda r: r["kong"].update(image="kong:latest"), "image differs"),
        (lambda r: r["kong"].update(version="1"), "version differs"),
        (lambda r: r["kong"]["controls"][0].update(received=99), "control"),
        (lambda r: r["relay"].update(record("relay", lambda i: 60)), "relay control must stop"),
        (lambda r: r["direct"].update(record("direct", lambda i: 100)), "direct control must stop"),
        (lambda r: r["kong"]["runs"][0].update(left_ms=2500), "the caller left at"),
        (lambda r: r["kong"]["runs"][0].update(tokens_after=70), "token times say"),
        (_slow_start, "token times say"),
        (lambda r: r["kong"]["runs"][0].update(calls=[]), "no model call"),
        (_died_early, "stopped before the caller left"),
        (lambda r: r.pop("kong"), "paths missing"),
        (lambda r: r["kong"].update(status="invalid", reason=""), "without a reason"),
    ],
)
def test_verify_catches_damage(tmp_path, change, message):
    records = {n: record(n) for n in ALL}
    change(records)
    save(tmp_path, list(records.values()))
    assert message in " ".join(problems(tmp_path, min_runs=RUNS))


def test_verify_catches_an_edited_summary(tmp_path):
    save(tmp_path, [record(n) for n in ALL])
    (tmp_path / "summary.json").write_text("{}")
    assert "summary.json" in " ".join(problems(tmp_path, min_runs=RUNS))


def test_every_image_is_pinned_by_digest():
    assert all("@sha256:" in t.image for t in ALL.values() if t.kind != "direct")
    assert all(f.setting and ALL[f.base].kind == "gateway" for f in FIXES)


def test_saved_results_pass_verify():
    assert problems(cli.MAIN) == []


def test_page_and_readme_match_results():
    assert site.check() == 0


def test_saved_restarts_and_real_results_are_consistent():
    assert restarts.check() == 0
    assert real.check() == 0


def test_failed_or_missing_docker_is_reported(monkeypatch):
    def missing(*_a, **_k):
        raise FileNotFoundError

    monkeypatch.setattr(runner.subprocess, "run", missing)
    with pytest.raises(Invalid, match="not installed"):
        runner.docker("ps")


def _serve(handler, fn):
    """Run fn(endpoint) against a throwaway server that stands in for a gateway."""

    async def go():
        app = web.Application()
        app.router.add_post("/v1/chat/completions", handler)
        app_runner = web.AppRunner(app)
        await app_runner.setup()
        server = web.TCPSite(app_runner, "127.0.0.1", 0)
        await server.start()
        port = server._server.sockets[0].getsockname()[1]
        try:
            return await fn(Endpoint(f"http://127.0.0.1:{port}/v1"))
        finally:
            await app_runner.cleanup()

    return asyncio.run(go())


def test_a_reply_that_is_not_a_chat_completion_is_an_error_not_a_crash():
    async def html(_request):
        return web.Response(text="<h1>hello</h1>", content_type="text/html")

    out = _serve(html, lambda ep: hang_up(ep, "x", False, "cancel", 0.5))
    assert out.error


def test_hang_up_that_never_reached_the_model_is_not_a_good_run(monkeypatch):
    async def black_hole(_request):
        await asyncio.sleep(3)
        return web.Response(status=500)

    monkeypatch.setattr(runner, "leave_after", lambda rep, runs: 0.1)
    monkeypatch.setattr(runner, "MAX_TRIES", 2)
    cases = [("non-streaming", "close", 0)]
    rows = _serve(black_hole, lambda ep: runner._hang_ups(FakeModel(), ep, DIRECT, cases, 1))
    assert rows[0]["error"] == NEVER_REACHED and rows[0]["tries"] == 2


def test_restart_summary_counts_starts_and_runs():
    quiet = {"error": None, "calls": [{"token_ms": [0] * 31}]}
    leak = {"error": None, "calls": [{"token_ms": [0] * 100}]}
    starts = [
        {"status": "scored", "runs": [quiet, quiet]},
        {"status": "scored", "runs": [leak, leak]},
        {"status": "invalid", "reason": "x"},
    ]
    fields = {"target": "t", "label": "T", "version": "1", "image": "i"}
    s = restarts._summary({**fields, "starts": starts})
    assert (s["starts"], s["starts_that_ran_on"]) == (2, 1)
    assert (s["runs"], s["runs_that_ran_on"]) == (4, 2)


def _real(after, n=real.REPS):
    def path(name):
        tail = 400 if name in real.WASTERS else after
        row = {"error": None, "tokens": 150 + tail, "tokens_at_hang_up": 150, "busy_after_s": 0}
        rows = [{**row, "exit": e} for e in EXITS for _ in range(n)]
        return {"target": name, "label": name, "runs": [{**row, "exit": "stay"}, *rows]}

    return {"paths": [path(n) for n in real.PATHS]}


def test_real_verdict_needs_every_path_to_agree_and_every_run():
    assert real.summarise(_real(after=3))["verdict"] == "confirmed"
    assert real.summarise(_real(after=300))["verdict"] == "not confirmed"
    never_reached = _real(after=3)
    for r in never_reached["paths"][3]["runs"][1:]:
        r |= {"tokens": 0, "tokens_at_hang_up": 0}
    assert real.summarise(never_reached)["verdict"] == "not confirmed"
    assert real.summarise(_real(after=3, n=real.REPS - 1))["verdict"] == "not confirmed"


def test_callers_leave_at_evenly_spread_moments():
    assert [leave_after(i, 4) for i in range(4)] == [1.0, 1.25, 1.5, 1.75]
