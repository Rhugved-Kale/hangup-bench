import json

from hangup import cli, real, restarts, site
from hangup.client import EXITS
from hangup.runner import MODES, Invalid, leave_after
from hangup.stats import dump, load, summarise
from hangup.targets import ALL, FIXES, GATEWAYS
from hangup.verify import problems

IMAGE = "x@sha256:0"


def row(mode, exit, rep, tokens, error=None):
    call = {"stream": False, "started_s": 0, "ended_s": 1, "tokens": tokens, "aborted": True}
    return {
        "mode": mode,
        "exit": exit,
        "rep": rep,
        "after_s": 1.0,
        "left_s": 1.0,
        "error": error,
        "tokens": tokens,
        "tokens_after": max(0, tokens - 20),
        "calls": [call],
    }


def record(name, tokens, runs=2):
    t = ALL[name]
    ctl = {"received": 100, "written": 100, "calls": 1}
    return {
        "target": name,
        "label": t.label,
        "kind": t.kind,
        "version": t.version,
        "image": t.image,
        "docs": t.docs,
        "setting": t.setting,
        "status": "scored",
        "controls": {"non-streaming": ctl, "streaming": ctl},
        "runs": [row(m, e, i, tokens(i)) for m in MODES for e in EXITS for i in range(runs)],
    }


def save(folder, records):
    (folder / "env.json").write_text(json.dumps({"runs_per_cell": 2, "tokens": 100}))
    for r in records:
        (folder / f"{r['target']}.json").write_text(json.dumps(r))
    (folder / "summary.json").write_text(dump(summarise(*load(folder))))


def good_set():
    return [record("direct", lambda i: 20), record("relay", lambda i: 20)] + [
        record(g.name, lambda i: 100) for g in GATEWAYS[:5]
    ]


def test_verdicts(tmp_path):
    save(
        tmp_path,
        [
            record("direct", lambda i: 20, runs=3),
            record("litellm", lambda i: 100),
            record("kong", lambda i: 100 if i == 0 else 20, runs=3),
            record("bifrost", lambda i: 21),
        ],
    )
    s = summarise(*load(tmp_path))
    got = {p["target"]: p["modes"]["non-streaming"]["verdict"] for p in s["paths"]}
    assert got == {"direct": "stops", "litellm": "wastes", "kong": "sometimes", "bifrost": "stops"}
    assert s["gateways"]["non-streaming"] == {"wastes": 1, "sometimes": 1, "scored": 3}


def test_verify_accepts_a_good_set(tmp_path):
    save(tmp_path, good_set())
    assert problems(tmp_path, min_runs=2) == []


def test_verify_catches_each_kind_of_damage(tmp_path):
    def after(change):
        records = good_set()
        change({r["target"]: r for r in records})
        save(tmp_path, records)
        return " ".join(problems(tmp_path, min_runs=2))

    assert "good runs" in after(lambda r: r["kong"]["runs"].pop())
    assert "good runs" in after(lambda r: r["kong"]["runs"][0].update(error="boom"))
    assert "digest" in after(lambda r: r["kong"].update(image="kong:latest"))
    assert "control" in after(lambda r: r["kong"]["controls"]["streaming"].update(received=99))
    assert "Docker itself" in after(lambda r: r["relay"].update(record("relay", lambda i: 60)))
    assert "left late" in after(lambda r: r["kong"]["runs"][0].update(left_s=1.5))
    assert "count mismatch" in after(lambda r: r["kong"]["runs"][0].update(tokens=1))
    save(tmp_path, good_set())
    (tmp_path / "summary.json").write_text("{}")
    assert "summary.json" in " ".join(problems(tmp_path, min_runs=2))


def test_every_image_is_pinned_by_digest():
    assert all("@sha256:" in t.image for t in ALL.values() if t.kind != "direct")
    assert all(f.setting and f.name.endswith("+fix") for f in FIXES)


def test_saved_results_pass_verify():
    assert problems(cli.MAIN) == []


def test_page_and_readme_match_results():
    assert site.check() == 0


def test_failed_docker_command_is_reported(monkeypatch):
    import subprocess

    from hangup import runner

    done = subprocess.CompletedProcess([], 1, stdout="", stderr="no daemon")
    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **k: done)
    try:
        runner.docker("ps")
    except Invalid as e:
        assert "no daemon" in str(e)
    else:
        raise AssertionError("expected Invalid")


def test_restart_summary_counts_starts_and_runs():
    quiet, leak = {"error": None, "tokens": 31}, {"error": None, "tokens": 100}
    starts = [
        {"status": "scored", "runs": [quiet, quiet]},
        {"status": "scored", "runs": [leak, leak]},
        {"status": "invalid", "reason": "x"},
    ]
    s = restarts._summary({"target": "t", "label": "T", "starts": starts})
    assert (s["starts"], s["failed_starts"], s["starts_that_leaked"]) == (2, 1, 1)
    assert (s["runs"], s["runs_that_leaked"]) == (4, 2)


def _real(after, n=real.REPS):
    def path(name):
        tail = 400 if name in ("litellm", "kong", "portkey") else after
        row = {"error": None, "tokens": 150 + tail, "tokens_at_hang_up": 150, "busy_after_s": 0}
        rows = [{**row, "exit": e} for e in EXITS for _ in range(n)]
        return {"target": name, "label": name, "runs": [{**row, "exit": "stay"}, *rows]}

    return {"paths": [path(n) for n in real.PATHS]}


def test_real_verdict_needs_every_path_to_agree_and_every_run():
    assert real.summarise(_real(after=3))["verdict"] == "confirmed"
    assert real.summarise(_real(after=300))["verdict"] == "not confirmed"
    assert real.summarise(_real(after=3, n=real.REPS - 1))["verdict"] == "not confirmed"


def test_saved_restarts_and_real_results_are_consistent():
    assert restarts.check() == 0
    assert real.check() == 0


def test_callers_leave_at_evenly_spread_moments():
    times = [leave_after(i, 4) for i in range(4)]
    assert times == [1.0, 1.25, 1.5, 1.75]
