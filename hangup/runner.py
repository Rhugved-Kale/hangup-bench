"""Start each path, hang up on it many times, and save what the model wrote."""

import asyncio
import json
import os
import platform
import random
import re
import shutil
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from functools import cache
from importlib.metadata import version
from pathlib import Path

from hangup.client import EXITS, REPLY_ERRORS, Endpoint, ask, hang_up
from hangup.model import INTERVAL_S, TOKENS, FakeModel, prompt
from hangup.targets import Target

MODEL_PORT = 18180
# Callers leave at evenly spread moments in this window. Some servers look for a dead caller on a
# timer, and one fixed moment can line up with that timer and look perfect by luck.
HANG_UP_WINDOW_S = (1.0, 2.0)
SILENT = 40  # tokens the "before first token" mode hides, so the caller leaves seeing nothing
MODES = {  # name -> (stream, silent tokens)
    "non-streaming": (False, 0),
    "streaming": (True, 0),
    "streaming-early": (True, SILENT),
}
READY_TIMEOUT_S = 180
WARM_UP = 60  # completed requests before a warm measurement, enough to reach every worker
MAX_TRIES = 5  # a request that never reached the model says nothing, so the run is repeated
NEVER_REACHED = "the caller left before the request reached the model"


class Invalid(Exception):
    """The path could not be measured. Never reported as a good result."""


def docker(*args: str) -> str:
    try:
        done = subprocess.run(["docker", *args], capture_output=True, text=True)
    except FileNotFoundError as e:
        raise Invalid("docker is not installed") from e
    if done.returncode:
        raise Invalid(f"docker {args[0]}: {done.stderr.strip()[-300:]}")
    return done.stdout.strip()


@cache
def model_host() -> str:
    """The host address that containers reach as host.docker.internal.

    Docker Desktop, on any system, forwards that name to loopback. Docker Engine on Linux uses the
    bridge address, which other machines cannot reach. The fake model is never on the network.
    """
    if docker("info", "-f", "{{.OperatingSystem}}") == "Docker Desktop":
        return "127.0.0.1"
    return docker("network", "inspect", "bridge", "-f", "{{(index .IPAM.Config 0).Gateway}}")


@asynccontextmanager
async def container(name: str, *args: str):
    """Run a detached container and always remove it, also when interrupted while starting."""
    subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    starting = asyncio.create_task(asyncio.to_thread(docker, "run", "-d", "--name", name, *args))
    try:
        await asyncio.shield(starting)
        yield
    finally:
        await asyncio.wait([starting])
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


@asynccontextmanager
async def running(target: Target, work: Path):
    """Yield an Endpoint for the target, starting and stopping its container if it has one."""
    if not target.image:
        yield Endpoint(f"http://{model_host()}:{MODEL_PORT}{target.path}")
        return
    name = "hangup-" + re.sub(r"\W", "-", target.name)
    args = ["--add-host", "host.docker.internal:host-gateway"]
    ports = (target.port, *target.extra_ports)
    for port in ports:
        args += ["-p", f"127.0.0.1::{port}"]
    for key, value in target.env.items():
        args += ["-e", f"{key}={value}"]
    for i, (inside, text) in enumerate(target.files.items()):
        file = work.resolve() / name / f"{i}-{Path(inside).name}"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        file.chmod(0o644)
        args += ["-v", f"{file}:{inside}"]
    async with container(name, *args, *target.docker_args, target.image, *target.args):
        urls = {p: await _published(name, p) for p in ports}
        key = await _set_up(target, urls, name)
        ep = Endpoint(urls[target.port] + target.path, target.model, key, target.headers)
        await _wait_ready(ep, name)
        yield ep


async def _published(name: str, port: int) -> str:
    """The host URL of a container port. Docker may list it a moment after the start."""
    for _ in range(20):
        try:
            return "http://" + docker("port", name, str(port)).splitlines()[0]
        except Invalid:
            _check_alive(name)
            await asyncio.sleep(0.5)
    raise Invalid(f"docker never published port {port}")


def _check_alive(name: str) -> None:
    if docker("inspect", "-f", "{{.State.Running}}", name) != "true":
        logs = subprocess.run(["docker", "logs", "--tail", "5", name], capture_output=True)
        raise Invalid(f"container exited: {(logs.stdout + logs.stderr).decode()[-400:]}")


async def _set_up(target: Target, urls: dict[int, str], name: str) -> str:
    if not target.setup:
        return target.api_key
    deadline = time.monotonic() + READY_TIMEOUT_S
    errors = {}  # in order, without repeats: the first real error is often the useful one
    while True:
        _check_alive(name)
        try:
            return await target.setup(urls)
        except Exception as e:  # not up yet
            errors[f"{type(e).__name__}: {e}"] = None
            if time.monotonic() > deadline:
                raise Invalid(f"setup failed: {'; '.join(errors)}"[:600]) from e
            await asyncio.sleep(2)


async def _wait_ready(ep: Endpoint, name: str) -> None:
    ep = replace(ep, max_tokens=1)  # the fake model reads the limit from the prompt instead
    deadline = time.monotonic() + READY_TIMEOUT_S
    while True:
        _check_alive(name)
        try:
            await asyncio.wait_for(ask(ep, prompt(f"{name}-ready", tokens=1), False), 10)
            return
        except (*REPLY_ERRORS, TimeoutError) as e:
            if time.monotonic() > deadline:
                raise Invalid(f"never became ready: {type(e).__name__}: {e}"[:400]) from e
            await asyncio.sleep(1)


async def control(model: FakeModel, ep: Endpoint, name: str, stream: bool) -> dict:
    """A caller that stays must get the whole reply from exactly one model call."""
    run = f"{name}-control-{'s' if stream else 'n'}"
    try:
        text = await ask(ep, prompt(run), stream)
    except REPLY_ERRORS as e:
        raise Invalid(f"control failed: {type(e).__name__}: {e}"[:400]) from e
    calls = model.calls.pop(run, [])
    result = {
        "received": len(re.findall(r"\bt\d+\b", text)),
        "written": sum(len(c.token_times) for c in calls),
        "calls": len(calls),
    }
    if result != {"received": TOKENS, "written": TOKENS, "calls": 1}:
        raise Invalid(f"control failed, stream={stream}: {result}")
    return result


async def _warm_up(ep: Endpoint, name: str, concurrency: int) -> None:
    gate = asyncio.Semaphore(concurrency)

    async def one(i: int) -> None:
        async with gate:
            await ask(ep, prompt(f"{name}-warm", tokens=1), stream=bool(i % 2))

    try:
        await asyncio.gather(*(one(i) for i in range(WARM_UP)))
    except REPLY_ERRORS as e:
        raise Invalid(f"warm-up failed: {type(e).__name__}: {e}"[:400]) from e


async def _settle(model: FakeModel, run: str, quiet_s: float = 1.0, reach_s: float = 2.5) -> None:
    """Wait until the model has been idle on this run for a while, so late retries count too."""
    began = time.monotonic()
    while time.monotonic() - began < 3 * TOKENS * INTERVAL_S:
        calls = model.calls.get(run, [])
        if not calls and time.monotonic() - began > reach_s:
            return
        if calls and all(c.ended for c in calls):
            if time.monotonic() - max(c.ended for c in calls) > quiet_s:
                return
        await asyncio.sleep(0.05)


def leave_after(rep: int, runs: int) -> float:
    first, last = HANG_UP_WINDOW_S
    return round(first + (last - first) * rep / runs, 4)


def _ms(moment: float | None, began: float) -> int | None:
    return None if moment is None else round((moment - began) * 1000)


async def one_run(
    model: FakeModel, ep: Endpoint, run: str, mode: str, exit: str, rep: int, after: float
) -> dict:
    """One hang-up. All times are in milliseconds since the caller started."""
    stream, silent = MODES[mode]
    began = time.monotonic()
    out = await hang_up(ep, prompt(run, silent), stream, exit, after)
    await _settle(model, run)
    calls = model.calls.pop(run, [])
    left = out.left_at
    return {
        "mode": mode,
        "exit": exit,
        "rep": rep,
        "after_ms": round(after * 1000),
        "left_ms": _ms(left, began),
        "error": out.error or (None if calls else NEVER_REACHED),
        "tokens_after": sum(t > left for c in calls for t in c.token_times) if left else None,
        "calls": [
            {
                "stream": c.stream,
                "started_ms": _ms(c.started, began),
                "ended_ms": _ms(c.ended, began),
                "aborted": c.aborted,
                "token_ms": [_ms(t, began) for t in c.token_times],
            }
            for c in calls
        ],
    }


async def _hang_ups(model: FakeModel, ep: Endpoint, target: Target, cases, runs: int) -> list[dict]:
    """Run the cases in parallel. Requests that never reached the model are tried again."""
    gate = asyncio.Semaphore(target.concurrency)

    async def job(mode: str, exit: str, rep: int, delay: float) -> dict:
        async with gate:
            await asyncio.sleep(delay)  # spread starts over one token interval
            for tries in range(1, MAX_TRIES + 1):
                run = f"{target.name}-{mode}-{exit}-{rep}-{tries}"
                row = await one_run(model, ep, run, mode, exit, rep, leave_after(rep, runs))
                row["tries"] = tries
                if row["error"] != NEVER_REACHED:
                    break
            return row

    rows = await asyncio.gather(*(job(*c, random.random() * INTERVAL_S) for c in cases))
    for row in rows:
        # A request given up on may still have been queued and answered later. That is waste too.
        for t in range(1, row["tries"]):
            late = f"{target.name}-{row['mode']}-{row['exit']}-{row['rep']}-{t}"
            if model.calls.pop(late, []):
                row["error"] = "an abandoned request reached the model later"
    return rows


async def measure(
    model: FakeModel, target: Target, modes, runs: int, work: Path, starts: int = 1, warm=True
) -> dict:
    """Measure a path over several container starts. Each start covers the whole time window."""
    record = {
        "target": target.name,
        "label": target.label,
        "kind": target.kind,
        "version": target.version,
        "image": target.image,
        "setting": target.setting,
        "concurrency": target.concurrency,
    }
    controls, rows = [], []
    try:
        for start in range(starts):
            async with running(target, work) as ep:
                if warm:
                    for stream in sorted({MODES[m][0] for m in modes}):
                        result = await control(model, ep, target.name, stream)
                        controls.append({"start": start, "stream": stream, **result})
                    await _warm_up(ep, target.name, target.concurrency)
                reps = range(start, runs, starts)
                cases = [(m, e, r) for r in reps for m in modes for e in EXITS]
                random.Random(f"{target.name}-{start}").shuffle(cases)
                got = await _hang_ups(model, ep, target, cases, runs)
                rows += [{"start": start, **row} for row in got]
        return {**record, "status": "scored", "controls": controls, "runs": rows}
    except Invalid as e:
        return {**record, "status": "invalid", "reason": str(e)}
    except Exception as e:  # one broken path must not end a long run
        return {**record, "status": "invalid", "reason": f"unexpected {type(e).__name__}: {e}"}


def environment(runs: int) -> dict:
    def out(*cmd):
        try:
            return subprocess.run(cmd, capture_output=True, text=True).stdout.strip()
        except FileNotFoundError:
            return ""

    cpu = out("sysctl", "-n", "machdep.cpu.brand_string") if sys.platform == "darwin" else ""
    if not cpu:
        names = re.findall(r"Model name:\s*(.+)", out("lscpu"))
        cpu = names[0] if names else platform.machine()
    return {
        "date": datetime.now(UTC).strftime("%Y-%m-%d"),
        "hardware": f"{cpu}, {os.cpu_count()} cores",
        "os": platform.platform(),
        "python": platform.python_version(),
        "docker": out("docker", "version", "--format", "{{.Server.Version}}"),
        "packages": {p: version(p) for p in ("aiohttp", "openai")},
        "tokens": TOKENS,
        "interval_s": INTERVAL_S,
        "hang_up_window_s": HANG_UP_WINDOW_S,
        "silent_tokens": SILENT,
        "warm_up_requests": WARM_UP,
        "runs_per_cell": runs,
    }


def write_record(file: Path, record: dict) -> None:
    text = json.dumps(record, separators=(",", ":"))
    file.write_text(re.sub(r'\{"(start|mode)":(\d+,"mode"|")', r"\n\g<0>", text) + "\n")


@asynccontextmanager
async def fake_model():
    model = FakeModel()
    try:
        await model.start(model_host(), MODEL_PORT)
    except OSError as e:
        raise Invalid(f"cannot listen on {model_host()}:{MODEL_PORT}: {e}") from e
    try:
        yield model
    finally:
        await model.stop()


async def run_all(targets: list[Target], modes, runs: int, out: Path, starts: int = 1) -> None:
    """Measure targets one after another into `out`, one JSON file each, plus env.json.

    Results appear in `out` only when the whole run has finished, so an interrupted run can neither
    damage nor mix with earlier results.
    """
    docker("version")
    part = out.with_name(out.name + ".partial")
    async with fake_model() as model:
        shutil.rmtree(part, ignore_errors=True)
        part.mkdir(parents=True)
        for target in targets:
            print(f"{target.label}: ", end="", flush=True)
            record = await measure(model, target, modes, runs, part / ".work", starts)
            write_record(part / f"{target.name}.json", record)
            print(record.get("reason") or f"{len(record['runs'])} runs", flush=True)
    env = environment(runs) | {"starts": starts, "targets": [t.name for t in targets]}
    (part / "env.json").write_text(json.dumps(env, indent=2) + "\n")
    shutil.rmtree(part / ".work", ignore_errors=True)
    shutil.rmtree(out, ignore_errors=True)
    part.rename(out)
