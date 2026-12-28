"""A fake OpenAI-style model that counts every token it writes and stops when its caller leaves.

The prompt carries the run id (`hangup-run:<id>`), because gateways may drop unknown headers
but always forward the prompt. `silent=<n>` makes the first n tokens invisible to the caller,
like a model that is still thinking. `tokens=<n>` sets the length of the reply.
"""

import asyncio
import json
import re
import time
from dataclasses import dataclass, field

from aiohttp import web

TOKENS = 100
INTERVAL_S = 0.05
MAX_TOKENS = 1000


@dataclass
class Call:
    """One request that reached the model."""

    run: str
    stream: bool
    started: float
    token_times: list[float] = field(default_factory=list)
    ended: float | None = None
    aborted: bool = False


def prompt(run: str, silent: int = 0, tokens: int = TOKENS) -> str:
    return f"Count upwards. hangup-run:{run} silent={silent} tokens={tokens}"


class FakeModel:
    def __init__(self, interval: float = INTERVAL_S):
        self.interval = interval
        self.calls: dict[str, list[Call]] = {}
        self._runner: web.AppRunner | None = None

    async def start(self, host: str, port: int) -> int:
        app = web.Application()
        app.router.add_post("/v1/chat/completions", self._chat)
        app.router.add_post("/chat/completions", self._chat)
        app.router.add_get("/v1/models", self._models)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, host, port)
        await site.start()
        return site._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()

    async def _models(self, _request: web.Request) -> web.Response:
        return web.json_response({"object": "list", "data": [{"id": "fake", "object": "model"}]})

    async def _chat(self, request: web.Request) -> web.StreamResponse:
        raw = await request.text()
        body = json.loads(raw)
        found = re.search(r"hangup-run:([\w.+-]+) silent=(\d+) tokens=(\d+)", raw)
        if not found:
            return web.json_response({"error": {"message": "no run id in prompt"}}, status=400)
        run, silent, tokens = found[1], int(found[2]), min(int(found[3]), MAX_TOKENS)
        call = Call(run, bool(body.get("stream")), time.monotonic())
        self.calls.setdefault(run, []).append(call)
        try:
            return await self._generate(request, body, call, silent, tokens)
        except (ConnectionError, asyncio.CancelledError):
            call.aborted = True
            raise
        finally:
            call.ended = time.monotonic()

    async def _generate(
        self, request, body, call: Call, silent: int, tokens: int
    ) -> web.StreamResponse:
        response = None
        if call.stream:
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
        for i in range(tokens):
            # Absolute deadlines, so slow writes do not stretch the schedule.
            await asyncio.sleep(call.started + (i + 1) * self.interval - time.monotonic())
            if request.transport is None or request.transport.is_closing():
                call.aborted = True
                return response or web.Response(status=499)
            call.token_times.append(time.monotonic())
            if response and i >= silent:
                await response.write(_sse(body, {"role": "assistant", "content": f"t{i} "}, None))
        if response:
            await response.write(_sse(body, {}, "stop"))
            await response.write(b"data: [DONE]\n\n")
            await response.write_eof()
            return response
        text = "".join(f"t{i} " for i in range(tokens))
        return web.json_response(_completion(body, text, tokens))


def _sse(body: dict, delta: dict, finish: str | None) -> bytes:
    chunk = {
        "id": "chatcmpl-fake",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": body.get("model", "fake"),
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return f"data: {json.dumps(chunk)}\n\n".encode()


def _completion(body: dict, text: str, tokens: int) -> dict:
    message = {"role": "assistant", "content": text}
    return {
        "id": "chatcmpl-fake",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": body.get("model", "fake"),
        "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": tokens, "total_tokens": tokens + 10},
    }
