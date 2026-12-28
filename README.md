# HangUp

**When a caller gives up on an AI answer, does the model stop writing?**

An AI gateway sits between an app and a model. When the caller leaves, the gateway has to pass that on, or the model
keeps writing an answer nobody will read. It is like a taxi driving on to the airport after you got out. HangUp counts
the tokens written after the caller has gone.

<!-- results:start -->
**7 of 18 self-hosted AI gateways let the model keep writing after the caller hung up on a non-streaming request.** A test model writes 100 tokens per reply. All were written, a median of at least 71 of them after the caller had gone. When streaming, only 1 of 18 never stopped.

The caller leaves after 1 to 2 seconds. Tokens written after that: median (min to max).

| Path | Version | Not streaming | Streaming | Streaming, left while the model was still thinking |
|---|---|---|---|---|
| No gateway |  | 0 (0 to 1), stops | 0 (0 to 1), stops | 0 (0 to 1), stops |
| Plain TCP relay (control) | socat 1.8.0.3 | 0 (0 to 1), stops | 0 (0 to 1), stops | 0 (0 to 1), stops |
| LiteLLM | 1.115.1 | 71 (61 to 81), never stops | 0 (0 to 1), stops | 0 (0 to 1), stops |
| New API | 1.0.0-rc.53 | 71 (61 to 81), never stops | 0 (0 to 1), stops | 0 (0 to 1), stops |
| Kong (ai-proxy) | 3.9.5 | 71 (61 to 81), never stops | 0 (0 to 1), stops | 0 (0 to 1), stops |
| APISIX (ai-proxy) | 3.21.0 | 71 (61 to 81), never stops | 6 (4 to 6), stops late | 17 (7 to 27), stops late |
| Portkey | 1.15.2 | 71 (61 to 81), never stops | 71 (61 to 81), never stops | 71 (61 to 81), never stops |
| Bifrost | 2.9.2 | 5 (0 to 10), stops late | 4 (0 to 6), stops late | 4 (0 to 9), stops late |
| Higress | 2.2.8 | 0 (0 to 1), stops | 0 (0 to 2), stops | 0 (0 to 1), stops |
| agentgateway | 1.8.1 | 0 (0 to 1), stops | 0 (0 to 1), stops | 0 (0 to 1), stops |
| OmniRoute | 3.8.56 | 0 (0 to 1), stops | 0 (0 to 1), stops | 0 (0 to 1), stops |
| FreeLLMAPI | 0.16.88 | 0 (0 to 1), stops | 0 (0 to 1), stops | 0 (0 to 1), stops |
| CLIProxyAPI | 8.1.39 | 0 (0 to 1), stops | 0 (0 to 1), stops | 0 (0 to 1), stops |
| 9router | 0.6.5 | 71.5 (61 to 81), never stops | 0 (0 to 1), stops | 0 (0 to 1), stops |
| magpie | 0.1.7899 | 0 (0 to 1), stops | 0 (0 to 1), stops | 0 (0 to 1), stops |
| Claude Code Router | 3.1.6 | 0 (0 to 1), stops | 0 (0 to 1), stops | 0 (0 to 1), stops |
| AIClient2API | 3.8.3 | 71 (61 to 81), never stops | 1 (1 to 2), stops | 12 (2 to 22), stops late |
| GPT-Load | 2.0.0-rc.72 | 0 (0 to 1), stops | 0 (0 to 1), stops | 0 (0 to 1), stops |
| Plano | 0.4.40 | 0 (0 to 1), stops | 1 (1 to 3), stops late | 15 (4 to 25), stops late |
| AxonHub | 1.0.0-rc.6 | 0 (0 to 1), stops | 0 (0 to 1), stops | 0 (0 to 1), stops |
| LiteLLM with cancel_on_disconnect | 1.115.1 | 0 (0 to 1), stops | 0 (0 to 1), stops | 0 (0 to 1), stops |
| Kong with lua_check_client_abort | 3.9.5 | 0 (0 to 1), stops once warm, **not after a restart** (see below) | 0 (0 to 1), stops | 0 (0 to 1), stops |
| APISIX with lua_check_client_abort | 3.21.0 | 0 (0 to 1), stops | 0 (0 to 1), stops | 0 (0 to 0), stops |

90 runs per cell over 3 container starts, after a warm-up. 2026-12-28, Apple M3, 8 cores, Docker 29.10.2. Minimal configuration with default settings, except: rows named *with ...* change one setting, FreeLLMAPI's request limit was raised, Bifrost's key check was off, and up to 10 requests ran at once, except on OmniRoute, which queues and got one at a time.

The settings: LiteLLM `general_settings.cancel_on_disconnect: true`; Kong `KONG_NGINX_PROXY_LUA_CHECK_CLIENT_ABORT=on`; APISIX `nginx_config.http_server_configuration_snippet: lua_check_client_abort on;`.

*Stops*: at most 2 extra tokens in every run. *Never stops*: the whole reply was written in more than half of the runs. *Stops late*: never the whole reply, but 3 or more extra tokens at least once. Three paths were measured again and three were added later; decision 15 says why.

Five projects with over 5,000 stars were left out because they need an external database or Redis. That condition was added later (decision 3), so read the result as 7 of the 18 measured, not as a share of all gateways.

**First requests after a restart:** 20 cold starts each, with 6 non-streaming hang-ups as the first requests. Kong with lua_check_client_abort: 22 of 120 hang-ups ran to the end, in 16 of 20 starts. No reply ran to the end in 20 starts: Bifrost, Higress, agentgateway, OmniRoute, FreeLLMAPI, CLIProxyAPI, magpie, Claude Code Router, GPT-Load, Plano, AxonHub, LiteLLM with cancel_on_disconnect, APISIX with lua_check_client_abort.

**Confirmed on a real engine** for 4 of the 7 (llama.cpp, Qwen2.5 0.5B, not streaming). llama.cpp itself looks for a closed connection about once a second, so even with no gateway it writes some tokens after the hang-up:

| Path | Median (min to max) |
|---|---|
| No gateway | 48 (2 to 121) |
| Plain TCP relay (control) | 47 (0 to 94) |
| Bifrost | 47 (2 to 118) |
| agentgateway | 46 (0 to 115) |
| LiteLLM with cancel_on_disconnect | 46 (4 to 94) |
| LiteLLM | 458 (405 to 505) |
| Kong (ai-proxy) | 460 (411 to 492) |
| Portkey | 452 (413 to 508) |
| 9router | 454 (417 to 508) |
<!-- results:end -->

Open `site/index.html` for the same results with a replay.

## Reproduce the main result

You need [uv](https://docs.astral.sh/uv/) and a running Docker (Docker Desktop, or Docker Engine on Linux).

```bash
git clone https://github.com/Rhugved-Kale/hangup-bench.git hangup
cd hangup
uv run hangup quick
```

While this repository is private, cloning needs a GitHub account that has been given access to it.

This compares no gateway, one gateway that wastes tokens and one that stops. It takes about two minutes after the image
downloads and prints `Main effect reproduced`.

## All commands

| Command | What it does |
|---|---|
| `uv run hangup run` | Measures every path and saves raw results. About 90 minutes and 15 GB of images |
| `uv run hangup run --targets kong,kong+fix --runs 6` | Measures only some paths, plus "No gateway", saved in `.work/custom`. 6 runs for each mode and way to leave, so 54 per path. Names are in `hangup/targets.py` |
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
[openbenchwork/hangup](https://github.com/openbenchwork/hangup), an unrelated project with the same name, was published
a few hours before this work began. It asks the same question with the same kind of fake model, for
LiteLLM, MLflow, Portkey, Bifrost, Envoy, nginx and Traefik, streaming and not, and shows LiteLLM's setting working. Where
the two overlap (LiteLLM, Portkey, Bifrost) they agree. It also tests chains of proxies and a second request format,
which this project does not.

[New Runtime](https://newruntime.com/tested/llm-gateway-failures-2026-12/) tested a *streaming* hang-up on LiteLLM,
Bifrost, Portkey and agentgateway, and [Sorami](https://sorami.com.au/research/llm-tokens-after-cancel/) measured
*streaming* cancels through LiteLLM and Bifrost on real vLLM and SGLang. What this
project adds: 15 more gateways, the nginx setting on Kong and APISIX, leaving before the first visible token, cold
starts, and one non-streaming comparison of several gateways on llama.cpp. Whether that justifies a second project is a
close call: see decision 17 in [DECISIONS.md](DECISIONS.md).

The repository is named after an earlier idea that was dropped when published work already covered it. See decision 1 in
[DECISIONS.md](DECISIONS.md).

MIT license.
