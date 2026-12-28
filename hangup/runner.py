"""Start each path, hang up on it many times, and save what the model wrote."""

import asyncio
import json
import os
import platform
import random
import re
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

import openai

from hangup.client import EXITS, Endpoint, ask, hang_up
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
TOO_EARLY = "the caller left before the request reached the model"
MAX_TRIES = 5  # a run that ends TOO_EARLY says nothing, so it is repeated and the tries are saved


class Invalid(Exception):
    """The path could not be measured. Never reported as a good result."""


def docker(*args: str) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True)
    if done.returncode:
        raise Invalid(f"docker {args[0]}: {done.stderr.strip()[-300:]}")
    return done.stdout.strip()


@asynccontextmanager
async def running(target: Target, work: Path):
    """Yield an Endpoint for the target, starting and stopping its container if it has one."""
    if not target.image:
        yield Endpoint(f"http://127.0.0.1:{MODEL_PORT}{target.path}")
        return
    name = "hangup-" + re.sub(r"\W", "-", target.name)
    cmd = ["run", "-d", "--name", name, "--add-host", "host.docker.internal:host-gateway"]
    ports = (target.port, *target.extra_ports)
    for port in ports:
        cmd += ["-p", f"127.0.0.1::{port}"]
    for key, value in target.env.items():
        cmd += ["-e", f"{key}={value}"]
    for i, (inside, text) in enumerate(target.files.items()):
        file = work.resolve() / name / f"{i}-{Path(inside).name}"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        file.chmod(0o644)
        cmd += ["-v", f"{file}:{inside}"]
    subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    try:
        await asyncio.to_thread(docker, *cmd, target.image, *target.args)
        urls = {p: "http://" + docker("port", name, str(p)).splitlines()[0] for p in ports}
        key = await _set_up(target, urls, name)
        ep = Endpoint(urls[target.port] + target.path, target.model, key, target.headers)
        await _wait_ready(ep, name)
        yield ep
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def _check_alive(container: str) -> None:
    if docker("inspect", "-f", "{{.State.Running}}", container) != "true":
        logs = subprocess.run(["docker", "logs", "--tail", "5", container], capture_output=True)
        raise Invalid(f"container exited: {(logs.stdout + logs.stderr).decode()[-400:]}")


async def _set_up(target: Target, urls: dict[int, str], container: str) -> str:
    if not target.setup:
        return target.api_key
    deadline = time.monotonic() + READY_TIMEOUT_S
    while True:
        _check_alive(container)
        try:
            return await target.setup(urls)
        except Exception as e:  # not up yet; the last error is reported if it never comes up
            if time.monotonic() > deadline:
                raise Invalid(f"setup failed: {type(e).__name__}: {e}") from e
            await asyncio.sleep(2)


async def _wait_ready(ep: Endpoint, container: str) -> None:
    ep = replace(ep, max_tokens=1)  # the fake model reads the limit from the prompt instead
    deadline = time.monotonic() + READY_TIMEOUT_S
    while True:
        _check_alive(container)
        try:
            await asyncio.wait_for(ask(ep, prompt(f"{container}-ready", tokens=1), False), 10)
            return
        except (openai.OpenAIError, TimeoutError) as e:
            if time.monotonic() > deadline:
                raise Invalid(f"never became ready: {type(e).__name__}: {e}"[:400]) from e
            await asyncio.sleep(1)


async def control(model: FakeModel, ep: Endpoint, name: str, stream: bool) -> dict:
    """A caller that stays must get the whole reply from exactly one model call."""
    run = f"{name}-control-{'s' if stream else 'n'}"
    try:
        text = await ask(ep, prompt(run), stream)
    except openai.OpenAIError as e:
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


async def _settle(model: FakeModel, run: str, quiet_s: float = 1.0) -> None:
    """Wait until the model has been idle on this run for a while, so late retries count too."""
    limit = time.monotonic() + 3 * TOKENS * INTERVAL_S
    while time.monotonic() < limit:
        calls = model.calls.get(run, [])
        if all(c.ended for c in calls):
            last = max((c.ended for c in calls), default=0)
            if calls and time.monotonic() - last > quiet_s:
                return
            if not calls and time.monotonic() > limit - 2.5 * TOKENS * INTERVAL_S:
                return
        await asyncio.sleep(0.05)


def leave_after(rep: int, runs: int) -> float:
    first, last = HANG_UP_WINDOW_S
    return round(first + (last - first) * rep / runs, 4)


async def one_run(
    model: FakeModel, ep: Endpoint, name: str, mode: str, exit: str, rep: int, after: float
) -> dict:
    stream, silent = MODES[mode]
    run = f"{name}-{mode}-{exit}-{rep}"
    began = time.monotonic()
    out = await hang_up(ep, prompt(run, silent), stream, exit, after)
    await _settle(model, run)
    calls = model.calls.pop(run, [])
    left, error = out.left_at, out.error
    if left and not any(c.started < left for c in calls):
        error = TOO_EARLY
    return {
        "mode": mode,
        "exit": exit,
        "rep": rep,
        "after_s": after,
        "left_s": round(left - began, 4) if left else None,
        "error": error,
        "tokens": sum(len(c.token_times) for c in calls),
        "tokens_after": sum(t > left for c in calls for t in c.token_times) if left else None,
        "calls": [
            {
                "stream": c.stream,
                "started_s": round(c.started - began, 4),
                "ended_s": round(c.ended - began, 4) if c.ended else None,
                "tokens": len(c.token_times),
                "aborted": c.aborted,
            }
            for c in calls
        ],
    }


async def measure(model: FakeModel, target: Target, modes, runs: int, work: Path) -> dict:
    record = {
        "target": target.name,
        "label": target.label,
        "kind": target.kind,
        "version": target.version,
        "image": target.image,
        "docs": target.docs,
        "setting": target.setting,
        "concurrency": target.concurrency,
    }
    try:
        async with running(target, work) as ep:
            controls = {}
            for stream in sorted({MODES[m][0] for m in modes}):
                key = "streaming" if stream else "non-streaming"
                controls[key] = await control(model, ep, target.name, stream)
            gate = asyncio.Semaphore(target.concurrency)
            rng = random.Random(target.name)

            async def job(mode, exit, rep, delay):
                async with gate:
                    await asyncio.sleep(delay)  # spread starts over one token interval
                    after = leave_after(rep, runs)
                    for tries in range(1, MAX_TRIES + 1):
                        row = await one_run(model, ep, target.name, mode, exit, rep, after)
                        row["tries"] = tries
                        if row["error"] != TOO_EARLY:
                            break
                    return row

            cases = [(m, e, r) for r in range(runs) for m in modes for e in EXITS]
            jobs = [job(*c, rng.random() * INTERVAL_S) for c in cases]
            rows = await asyncio.gather(*jobs)
            return {**record, "status": "scored", "controls": controls, "runs": rows}
    except Invalid as e:
        return {**record, "status": "invalid", "reason": str(e)}


def environment(runs: int) -> dict:
    def out(*cmd):
        try:
            return subprocess.run(cmd, capture_output=True, text=True).stdout.strip()
        except FileNotFoundError:
            return ""

    cpu = out("sysctl", "-n", "machdep.cpu.brand_string") or platform.processor()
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
        "runs_per_cell": runs,
    }


async def run_all(targets: list[Target], modes, runs: int, out: Path) -> list[dict]:
    """Measure targets one after another. Writes one JSON file per target plus env.json."""
    out.mkdir(parents=True, exist_ok=True)
    (out / "env.json").write_text(json.dumps(environment(runs), indent=2) + "\n")
    model = FakeModel()
    # Containers on Linux reach the host through the bridge address, not through loopback.
    await model.start("127.0.0.1" if sys.platform == "darwin" else "0.0.0.0", MODEL_PORT)
    records = []
    try:
        for target in targets:
            print(f"{target.label}: ", end="", flush=True)
            record = await measure(model, target, modes, runs, out / ".work")
            text = json.dumps(record, indent=None, separators=(",", ":"))
            (out / f"{target.name}.json").write_text(text.replace('{"mode"', '\n{"mode"') + "\n")
            records.append(record)
            print(record.get("reason") or f"{len(record['runs'])} runs", flush=True)
    finally:
        await model.stop()
    return records
