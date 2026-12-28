"""A caller that sends one request and leaves early, in one of three ways.

close    raw socket closed by hand, no HTTP library involved
timeout  OpenAI SDK request timeout. On a stream the SDK timeout restarts with every chunk and
         never fires, so a total deadline (`asyncio.timeout`) is used there instead
cancel   the task awaiting the OpenAI SDK is cancelled, as web frameworks do on Stop

On the network all three look the same: the client closes the connection. They check that common
client code really does close it, and are not three independent kinds of hang-up.
"""

import asyncio
import json
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import openai

EXITS = ("close", "timeout", "cancel")


class BadReply(Exception):
    """The server answered with something that is not a chat completion."""


REPLY_ERRORS = (openai.OpenAIError, OSError, BadReply)


@dataclass
class Endpoint:
    base_url: str
    model: str = "fake"
    api_key: str = "sk-local"
    headers: dict[str, str] = field(default_factory=dict)
    max_tokens: int | None = None


@dataclass
class Outcome:
    left_at: float | None = None  # monotonic time of the hang-up, None if the reply finished
    error: str | None = None  # set if the request failed before the hang-up
    text: str = ""


async def ask(ep: Endpoint, prompt: str, stream: bool) -> str:
    """Send one request with the OpenAI SDK and return the full text."""
    async with _sdk(ep, timeout=120) as sdk:
        return await _sdk_call(sdk, ep, prompt, stream)


async def hang_up(ep: Endpoint, prompt: str, stream: bool, exit: str, after: float) -> Outcome:
    """Send one request and leave after `after` seconds."""
    how = {"close": _close, "timeout": _timeout, "cancel": _cancel}[exit]
    try:
        return await how(ep, prompt, stream, after)
    except REPLY_ERRORS as e:
        return Outcome(error=f"{type(e).__name__}: {e}"[:300])


def _sdk(ep: Endpoint, timeout: float) -> openai.AsyncOpenAI:
    # Retries off: an SDK retry after a timeout would start a second generation.
    return openai.AsyncOpenAI(
        base_url=ep.base_url,
        api_key=ep.api_key,
        default_headers=ep.headers,
        timeout=timeout,
        max_retries=0,
    )


async def _sdk_call(sdk, ep: Endpoint, prompt: str, stream: bool) -> str:
    messages = [{"role": "user", "content": prompt}]
    limit = {"max_tokens": ep.max_tokens} if ep.max_tokens else {}
    if not stream:
        reply = await sdk.chat.completions.create(model=ep.model, messages=messages, **limit)
        try:
            return reply.choices[0].message.content or ""
        except (AttributeError, IndexError, TypeError) as e:
            raise BadReply(f"not a chat completion: {str(reply)[:200]}") from e
    parts = []
    async with await sdk.chat.completions.create(
        model=ep.model, messages=messages, stream=True, **limit
    ) as chunks:
        async for chunk in chunks:
            if chunk.choices:
                parts.append(chunk.choices[0].delta.content or "")
    return "".join(parts)


async def _timeout(ep, prompt, stream, after) -> Outcome:
    async with _sdk(ep, timeout=120 if stream else after) as sdk:
        try:
            async with asyncio.timeout(after if stream else None):
                text = await _sdk_call(sdk, ep, prompt, stream)
        except (TimeoutError, openai.APITimeoutError):
            return Outcome(left_at=time.monotonic())
    return Outcome(text=text, error="reply finished before the hang-up")


async def _cancel(ep, prompt, stream, after) -> Outcome:
    async with _sdk(ep, timeout=120) as sdk:
        task = asyncio.create_task(_sdk_call(sdk, ep, prompt, stream))
        done, _ = await asyncio.wait([task], timeout=after)
        if done:
            return Outcome(text=task.result(), error="reply finished before the hang-up")
        left_at = time.monotonic()
        task.cancel()
        await asyncio.wait([task])
        return Outcome(left_at=left_at)


async def _close(ep, prompt, stream, after) -> Outcome:
    url = urlsplit(ep.base_url)
    body = {"model": ep.model, "stream": stream, "messages": [{"role": "user", "content": prompt}]}
    if ep.max_tokens:
        body["max_tokens"] = ep.max_tokens
    data = json.dumps(body).encode()
    headers = {
        "Host": url.netloc,
        "Content-Type": "application/json",
        "Content-Length": str(len(data)),
        "Authorization": f"Bearer {ep.api_key}",
        **ep.headers,
    }
    head = f"POST {url.path}/chat/completions HTTP/1.1\r\n"
    head += "".join(f"{k}: {v}\r\n" for k, v in headers.items()) + "\r\n"
    reader, writer = await asyncio.open_connection(url.hostname, url.port)
    got = bytearray()

    async def drain():
        while chunk := await reader.read(65536):
            got.extend(chunk)

    reading = asyncio.create_task(drain())
    try:
        writer.write(head.encode() + data)
        done, _ = await asyncio.wait([reading], timeout=after)
        status = bytes(got[:12])
        if done or (got and status[9:12] != b"200"):
            return Outcome(error=f"ended early: {bytes(got[:200])!r}")
        if b"[DONE]" in got or (not stream and b'"choices"' in got):
            return Outcome(error="the reply was complete before the caller left")
        return Outcome(left_at=time.monotonic())
    finally:
        reading.cancel()
        writer.close()
