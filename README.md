# HangUp

**Press Stop on an AI answer. Does the model actually stop?**

An AI gateway sits between an app and a model. When the caller leaves, the gateway has to pass that on, or the model
keeps writing an answer nobody will read. It is like a taxi driving on to the airport after you got out. HangUp counts
the tokens written after the caller has gone.

<!-- results:start -->
<!-- results:end -->

Open `site/index.html` for the same results with a replay.

## Reproduce the main result

You need [uv](https://docs.astral.sh/uv/) and a running Docker.

```bash
git clone https://github.com/Rhugved-Kale/hangup-bench.git hangup
cd hangup
uv run hangup quick
```

This compares no gateway, one gateway that wastes tokens and one that stops. It takes about two minutes after the image
downloads and prints `Main effect reproduced`.

## All commands

| Command | What it does |
|---|---|
| `uv run hangup run` | Measures every path and saves raw results. About 90 minutes and 15 GB of images |
| `uv run hangup run --targets kong,kong+fix --runs 6` | Measures only some paths, saved in `.work/custom` |
| `uv run hangup verify` | Checks controls, run counts, pinned versions, and rebuilds the summary from raw data |
| `uv run hangup site` | Rebuilds the page and the tables above. Add `--check` to only compare |
| `uv run hangup real` | Repeats a subset with llama.cpp. Downloads a 0.5 GB model. About 15 minutes |
| `uv run hangup restarts` | Hangs up on the first requests after 20 cold starts of each path that stops. About 75 minutes |
| `scripts/verify.sh` | Everything above that needs no long run, plus tests, lint and a clean install |

Port 18180 on your machine must be free. The fake model uses it. Your own gateway can be added as one entry in
[`hangup/targets.py`](hangup/targets.py).

## How it works

```
caller (leaves after 1 to 2 s)  ->  gateway in Docker  ->  fake model (counts tokens, stops when disconnected)
```

- **Extra tokens** = tokens the model wrote after the caller left. With no gateway that is 0 or 1. A hang-up that came
  before the request reached the model counts as a failed run, never as a good one.
- The caller leaves by closing the socket, by a client timeout, or by cancelling the task. All three look the same on the
  network, so they check client code and are not independent kinds of hang-up.
- **Controls.** A caller who stays must get the full reply from exactly one model call, or the path is "not measured",
  never "good". A plain TCP relay in Docker must add nothing, or Docker would be to blame.
- Raw data for every run is in [`results/`](results). Method choices, and the arguments against them, are in
  [DECISIONS.md](DECISIONS.md).

## Limits

- It shows what happens *if* a caller leaves, not how often that happens.
- The waste is simply the rest of the reply. Longer replies waste more.
- It matters for engines that stop when the connection closes. Some hosted providers bill the full reply anyway.
- The model is reached over plain HTTP. Over HTTPS, LiteLLM's setting is reported to stop the model only after 30 s,
  unless `DISABLE_AIOHTTP_TRANSPORT=True` is set ([#56017](https://github.com/BerriAI/litellm/issues/56017)). Not tested
  here.
- One version of each gateway, minimal configuration, one chat route. This is not a ranking of overall quality.
- Finishing the reply can be deliberate, for example to log usage or fill a cache.

## Earlier work

People reported parts of this first: LiteLLM [#37140](https://github.com/BerriAI/litellm/issues/37140) and
[#58558](https://github.com/BerriAI/litellm/issues/58558), Portkey streaming
[#1988](https://github.com/Portkey-AI/gateway/issues/1988), New API
[#8140](https://github.com/QuantumNous/new-api/issues/8140) with proposed fixes in
[#3469](https://github.com/QuantumNous/new-api/pull/3469) and
[#8809](https://github.com/QuantumNous/new-api/pull/8809), 9router
[#5188](https://github.com/decolua/9router/issues/5188), and APISIX streaming, fixed in
[#13254](https://github.com/apache/apisix/pull/13254).
[New Runtime](https://newruntime.com/tested/llm-gateway-failures-2026-12/) tested a *streaming* hang-up on LiteLLM,
Bifrost, Portkey and agentgateway, and [Sorami](https://sorami.com.au/research/llm-tokens-after-cancel/) measured
*streaming* cancels through LiteLLM and Bifrost on real vLLM and SGLang. HangUp adds non-streaming requests, leaving
before the first visible token, more gateways, the settings that fix it, and behaviour after a restart.

The repository is named after an earlier idea that was dropped when published work already covered it. See decision 1 in
[DECISIONS.md](DECISIONS.md).

MIT license.
