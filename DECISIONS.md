# Decisions

Notes on how the benchmark works and why, including what went wrong along the way. The code is short, so most of the
thinking ended up here.

## What gets counted

The number in the tables is how many tokens the model wrote after the caller left.

The first version compared each gateway run with a run that had no gateway, and reported the difference. That broke on
OmniRoute, which scored minus 22. OmniRoute queues requests, and with ten in flight many callers had left before the
model was even called. A slow start looked like a quick stop.

Counting from the moment the caller leaves avoids this. If the request never reached the model, the run is marked as
failed and tried again, up to five times. OmniRoute is measured one request at a time.

## When the caller leaves

Callers leave at evenly spread moments between 1 and 2 seconds.

At first they all left at exactly 1.0 s, and Bifrost came out perfect with 0 extra tokens. It turned out that Bifrost
checks for a dead caller every half second, so 1.0 s landed right on a check. Moving the hang-up between 0.8 and 1.6 s
gave anything from 0 to 11 extra tokens. The whole data set was thrown out and measured again with spread times. The old
one is in `results/attempts/fixed-hang-up-time`. The gateways that never stop were the same both times.

The caller can close the socket, hit a client timeout, or cancel its task. A check on the wire showed that all three
send the same thing: a normal connection close. They are useful for checking client code, but 90 runs per cell means 30
moments measured three ways. It does not mean 90 independent samples.

## The third column: leaving while the model is silent

People often give up while nothing has appeared yet. A gateway that only notices a closed connection when it next writes
will miss that. To test it, the fake model writes 40 hidden tokens before the first visible one, like a model that is
thinking.

APISIX, Plano and AIClient2API stop late here. How late depends on the 40, so compare the verdicts in that column and
don't read much into the exact numbers.

## Verdicts

| Verdict | Meaning |
|---|---|
| never stops | the whole reply was written in more than half of the runs |
| sometimes runs on | the whole reply was written at least once |
| stops late | never the whole reply, but 3 or more extra tokens at least once |
| stops | at most 2 extra tokens in every run |

An earlier rule called a gateway wasteful at a median of 10 extra tokens. That put Bifrost right on the line, and used
one word for two different things: a gateway that is half a second slow and one that never notices. The rule changed
late, after a trial run, which is a fair thing to be suspicious of. The non-streaming headline is the same under both
rules, and the raw data is there for anyone who wants to apply another one.

## Warm and cold are measured apart

Kong with `lua_check_client_abort` had 270 clean runs in the first full measurement. In a small trial it had let one
reply run to the end. Six more restarts showed the same thing twice, always on the first requests after a start.

So the main test now sends 60 requests to warm up every gateway, then measures over 3 container starts in shuffled order.
A second test, `hangup restarts`, starts each gateway 20 times and hangs up on the first 6 requests. Kong's setting
failed in 16 of those 20 starts. Showing only the warm number would have hidden that.

The cold test covers non-streaming requests only, and uses the same request order in every start.

## Which gateways

The rule: open source, mainly an API or AI gateway, more than 5,000 GitHub stars, a stable release in the last 12 months,
not archived, and able to run on a laptop from a public image without an account.

Finding everything that fits was harder than expected. The first list had 8 gateways. Two later searches turned up 10
more, and the result went from 5 of 8 to 6 of 15 to 7 of 18. The starting guess was that most gateways would fail this
test. They don't. There may be others missing, and adding them could move the number again.

These were looked at and left out:

| Project | Why |
|---|---|
| Manifest LLM Gateway, Sub2API, Claude Relay Service, Tyk, CoAI | Need an external database or Redis |
| kgateway | Needs Kubernetes |
| MCP Context Forge | Mainly a gateway for tools (MCP) |
| Traefik, MLflow | An LLM gateway is a side feature |
| One API | Last stable release in February 2025 |
| TensorZero | Archived |
| OpenCodex, Experiential | No public image found under the project's name |
| Grok2API | Works with Grok only |
| Helicone | Last release in August 2025. Its separate AI gateway has under 5,000 stars |
| Agent Router (Envoy), any-llm, LLM Gateway, GoModel, Olla | Under 5,000 stars |

The first row is the weak spot. "No external database or Redis" was not in the original rule. It was added later to keep
the work manageable. With those five included, the count could land anywhere from 7 to 12 out of 23. That is why the
README says "7 of the 18 measured".

## Versions and settings

Each gateway runs the newest release its project publishes as an image. New API, GPT-Load and AxonHub mark a release
candidate as latest, so that is what was tested. 9router's GitHub releases stop at 0.5.35 while its images go up to
0.6.5. Both were measured, and both never stop on non-streaming requests.

Configuration is the minimum needed to reach the fake model, with two exceptions. Bifrost ran with
`enforce_auth_on_inference: false`, since its key check needs a separate setup step. FreeLLMAPI refuses more than 120
requests a minute by default, so `PROXY_RATE_LIMIT_RPM` was raised.

## Settings that help

LiteLLM has `cancel_on_disconnect`, made for exactly this and off by default.

Kong and APISIX run on nginx, which has `lua_check_client_abort`. Both projects document a way to pass nginx directives
through, but neither recommends this one for AI traffic, so test it before relying on it.

No setting turned up for New API, Portkey, 9router or AIClient2API. A request timeout limits the waste, but it also cuts
off callers who are still waiting.

## Gateways in Docker, everything else on the host

Four of the first eight gateways have no simple macOS binary, so running them all on the host was out. Putting everything
inside Docker would have made the client and the fake model harder to debug.

The catch is that Docker's port forwarding could delay or swallow a hang-up. A plain TCP relay (`socat`) runs in Docker
as its own path to check for that. It adds nothing.

## The real engine

The fake model counts exactly and costs nothing, but it is still fake. `hangup real` repeats part of the test with
llama.cpp and a small Qwen model. It covers 4 of the 7 gateways that never stop.

The first attempt came out as "not confirmed", for two reasons that had nothing to do with the gateways. The model often
finished its reply before the caller left. And callers left after exactly 1.0 s, while llama.cpp looks for closed
connections about once a second, so runs fell on either side of that check.

Replies now have a fixed length and hang-up times are spread out. The pass rule got stricter (all 15 runs must be usable)
and the thresholds stayed the same. Three later runs all came out as "confirmed", and the earlier files are in
`results/real/`. A column showing how long the engine stayed busy was dropped, because LiteLLM's median moved between 4.8
and 7.5 s from one run to the next.

## Paths that were measured again

- FreeLLMAPI: 99 of 270 runs were refused by its rate limit.
- agentgateway: one caller left 139 ms late, over the 100 ms limit, and two runs around it had 4 extra tokens. The test
  machine had stalled. The second measurement was clean.
- 9router: moved to 0.6.5.
- Claude Code Router, cold starts only: one of 20 failed because Docker had not listed the port yet.

In the main test the whole path was measured again each time. Dropping single bad runs or loosening the limit would have
been quicker and harder to defend. The replaced files are in `results/attempts/replaced/`, and `results/main/env.json`
gives the reason for each. The failed cold-start file was not kept.

One Higress run looks like a smaller version of the same stall: 2 extra tokens, and a caller 72 ms late. It was inside the
limit, so it stayed.

A few early trials were never saved: OmniRoute's minus 22, the sweep that exposed Bifrost's timer, and the six extra Kong
restarts. No published number depends on them. Version and image fields were added to the cold-start files afterwards,
from the pinned list used to run them.

## Similar work

Before the full measurement there was a rule for giving up: stop if someone had already published a non-streaming
comparison of 5 or more self-hosted gateways, or if fewer than 2 of 5 gateways wasted tokens in a small trial. The trial
found 5 of 8.

The first search found only streaming tests, by [New Runtime](https://newruntime.com/tested/llm-gateway-failures-2026-12/)
and [Sorami](https://sorami.com.au/research/llm-tokens-after-cancel/). Then, with the results already in, a third search
found [openbenchwork/hangup](https://github.com/openbenchwork/hangup). It had gone public on 27 December 2026 at 19:26
UTC, about two and a half hours before the first commit here. It asks the same question and covers non-streaming requests
for LiteLLM, MLflow, Portkey, Bifrost, Envoy, nginx and Traefik.

Does that trigger the rule? It depends on what counts as a gateway. That project calls all seven LLM gateways, which would
mean stop. Under the selection above it is three, or four with MLflow, since Envoy, nginx and Traefik are general proxies.
But Kong and APISIX are counted here as API gateways, so Traefik arguably should be too, and that makes five. Continuing
was a judgement call, and someone reading the rule strictly would have stopped. `hangup kill-test` prints both counts.

What this benchmark adds, as far as those searches show:

- 15 more gateways
- the nginx setting on Kong and APISIX
- leaving before the first visible token
- cold starts
- a non-streaming comparison of several gateways on llama.cpp. Real engines had been used before: Sorami tested LiteLLM
  and Bifrost on vLLM and SGLang with streaming, and [LiteLLM #56017](https://github.com/BerriAI/litellm/issues/56017)
  measured LiteLLM on vLLM both ways

## The name

The repository and package are called `hangup-bench` because of the project above. The command is still `hangup`, since it
is shorter to type. Anyone who needs both tools installed would have to rename one.
