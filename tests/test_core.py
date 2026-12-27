import asyncio

import pytest

from hangup.client import EXITS, Endpoint, ask, hang_up
from hangup.model import FakeModel, prompt


async def _with_model(fn, **kw):
    model = FakeModel(**kw)
    port = await model.start("127.0.0.1", 0)
    try:
        return await fn(model, Endpoint(f"http://127.0.0.1:{port}/v1"))
    finally:
        await model.stop()


@pytest.mark.parametrize("stream", [True, False])
def test_full_reply_has_every_token(stream):
    async def go(model, ep):
        text = await ask(ep, prompt("r", tokens=20), stream)
        return text, model.calls["r"]

    text, calls = asyncio.run(_with_model(go, interval=0.005))
    assert text.split() == [f"t{i}" for i in range(20)]
    assert len(calls) == 1 and len(calls[0].token_times) == 20 and not calls[0].aborted


@pytest.mark.parametrize("exit", EXITS)
@pytest.mark.parametrize("stream", [True, False])
def test_direct_hang_up_stops_the_model(stream, exit):
    async def go(model, ep):
        out = await hang_up(ep, prompt("r"), stream, exit, after=0.3)
        await asyncio.sleep(0.15)
        return out, model.calls["r"][0]

    out, call = asyncio.run(_with_model(go, interval=0.02))
    assert out.error is None and call.aborted
    assert 8 <= len(call.token_times) <= 17
    assert sum(t > out.left_at for t in call.token_times) <= 2


def test_silent_tokens_are_counted_but_not_sent():
    async def go(model, ep):
        return await ask(ep, prompt("r", silent=15, tokens=20), True), model.calls["r"][0]

    text, call = asyncio.run(_with_model(go, interval=0.005))
    assert len(text.split()) == 5 and len(call.token_times) == 20


def test_reply_that_finishes_first_is_an_error_not_a_result():
    async def go(_model, ep):
        return [
            await hang_up(ep, prompt("r", tokens=3), s, e, 1.0)
            for e in EXITS
            for s in (True, False)
        ]

    outs = asyncio.run(_with_model(go, interval=0.005))
    # The raw socket stays open after a finished keep-alive reply, so only the SDK exits can tell.
    assert all(o.error for o in outs[2:])
