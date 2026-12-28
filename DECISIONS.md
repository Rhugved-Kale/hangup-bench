# Decisions

## 1. Dropped the first idea and switched to HangUp
**Context.** The first idea was a map of which agent frameworks run a tool call whose arguments were cut off. Its rule, written in advance: switch if a published comparison covering 6 or more frameworks exists.

**Evidence.** [agent-faultbench](https://github.com/simin-yuan/agent-faultbench) (`suites/cutoff`; its predecessor agent-cutoff-bench dates from 19 Oct 2026) sends the same cut-off call from a fake server to 7 clients: LangGraph, LangGraph.js, OpenAI Agents SDK, smolagents, Codex CLI, Hermes Agent and NeMo Agent Toolkit. Semantic Kernel is measured in the same repo. Saved in `results/kill-test/first-idea-prior-art.json`.

**Options.**
1. Continue, arguing that CLIs are not frameworks and Python and JS are one. That gives fewer than 6 in the table.
2. Continue with a narrower claim: all cut positions, 12 frameworks, which guard works.
3. Switch.

**Choice: 3.** Option 1 reinterprets the rule after seeing the evidence. Option 2 has real merit, because that work uses one cut point and covers only 3 of the 12 planned frameworks, but the rule has no such exception. The other half of the kill test (running all 12 frameworks) was not run, because one condition is enough to switch.

**Best argument against.** The cut-position sweep and the guard comparison would still have been new.

**What would change it.** A deliberate decision to accept a narrower contribution that builds on agent-faultbench.

## 2. HangUp goes ahead: prior art is narrower
Closest published measurements found:
- [New Runtime, 22 Dec 2026](https://newruntime.com/tested/llm-gateway-failures-2026-12/): LiteLLM, Bifrost, Portkey and agentgateway, fake provider, one *streaming* hang-up case, 3 runs. A later review found this one; the first search missed it.
- [Sorami, 20 Oct 2026](https://sorami.com.au/research/llm-tokens-after-cancel/): LiteLLM and Bifrost, real vLLM and SGLang, *streaming* only.

(A third, larger one was found later: see decision 17.) Neither tests non-streaming requests, so the rule (stop if a published non-streaming comparison covers 5 or more gateways) was judged not met at that point; decision 17 reopens the question. Both serve as cross-checks for the streaming numbers here. What this project adds is listed in decision 17.

## 3. Which gateways
**Rule, fixed before measuring:** open source, primarily an API or AI gateway, 5,000+ GitHub stars, stable release in the last 12 months, not archived, runs on a laptop from a public image without an account.

**The rule was hard to apply completely.** The first list held only gateways already known (8 measured). One review found 13 more repositories over 5,000 stars, and 7 of them were added. A second review found 3 more, also added: magpie, Claude Code Router, AIClient2API. There is no complete list of AI gateways, so another may still be missing.

**Not measured, and why:**

| Project | Reason |
|---|---|
| Manifest LLM Gateway, Sub2API, Claude Relay Service, Tyk, CoAI | Need an external database or Redis. Not in the original rule; added afterwards to limit the work |
| kgateway | Needs Kubernetes |
| MCP Context Forge | Primarily a gateway for tools (MCP) |
| Traefik, MLflow | An LLM gateway is not the main product |
| One API | Last stable release in Feb 2025 |
| TensorZero | Archived |
| OpenCodex, Experiential | No public image found under the project's name |
| Grok2API | Only for Grok |
| Helicone | Last release in Aug 2025. Its separate AI gateway has under 5,000 stars |
| Agent Router (Envoy), any-llm, LLM Gateway, GoModel, Olla | Under 5,000 stars |

**Versions.** The newest release published as an image. New API, GPT-Load and AxonHub mark a release candidate as latest, so that was measured. 9router's GitHub releases stop at 0.5.35 (July) while its images reach 0.6.5 (December). 0.5.35 was measured first, then replaced by 0.6.5.

**What would change it.** Each gateway is one entry in `hangup/targets.py`.

## 4. Gateways in Docker, model and client on the host
**Options.** (a) Everything on the host: four gateways have no simple macOS binary. (b) Everything inside one Docker network: harder to run and debug. (c) Gateways in Docker, the rest on the host.

**Choice: c**, plus a control. Docker's port forwarding could hide or delay a hang-up, so a plain TCP relay (`socat`) runs in Docker as its own path. If the relay added tokens, Docker would be to blame and the results would be invalid.

## 5. Kill test for HangUp: continue
3 runs per exit, non-streaming: 5 of 8 gateways wrote about 81 tokens nobody would read (LiteLLM, New API, Kong, APISIX, Portkey). Bifrost, Higress and agentgateway stopped. The rule needed 2 of 5. Raw data in `results/kill-test/hangup/`; prior art in `results/kill-test/hangup-prior-art.json`. Recheck with `uv run hangup kill-test --check`.

## 6. What counts as "wastes" (first version, replaced by decision 14)
A path *wastes* in a mode if its median is 10 or more extra tokens (half a second of writing). It *sometimes* wastes if only its maximum is. Timing noise is 1 to 2 tokens. The median and the full range are always shown, so a reader can apply another threshold.

## 7. A third mode: streaming, leaving before the first visible token
**Why.** Users often press Stop while nothing has appeared yet. A gateway that only notices a dead caller when it next writes will not notice then. The fake model writes 40 hidden tokens first, like a model that is thinking.

## 8. Settings tested as fixes
Tested only where a setting was found: LiteLLM `cancel_on_disconnect` (documented for this purpose), and nginx's `lua_check_client_abort` on Kong and APISIX (generic nginx directive, added through each project's documented injection mechanism, not a setting either project recommends for this). No setting was found for New API, Portkey, 9router or AIClient2API.

## 9. Fresh restarts are measured separately
**Why.** In a trial, Kong with `lua_check_client_abort` ran one hang-up to the end, yet the later 270-run measurement had none. All three modes there come from one container start. Six more starts showed the leak twice, always among the first requests.

**Choice.** 20 fresh starts with 6 hang-ups each, for every path that looked good, not only for Kong. Showing only the clean 270-run number would have hidden the leak.

## 10. The real-engine test was corrected once
**First attempt** (`results/real/attempt-1`): "not confirmed". Two faults in the test:
1. The small model sampled randomly and often ended its reply by itself, sometimes before the caller left. Only 10 to 14 of 15 runs per path were usable.
2. The caller left after 1.0 s, and llama.cpp looks for a closed connection about once a second, so runs landed on either side of that check, even with no gateway.

**Change.** The engine runs with `--ignore-eos --temp 0`, so every reply has the same length, and the caller leaves at spread moments (see decision 11). The pass rule was made stricter (all 15 runs must be usable) and its thresholds were not changed.

## 11. Hang-up times are spread out (this replaced a full measurement)
**What went wrong.** The first 30-run measurement always hung up after exactly 1.0 s, and gave Bifrost a median of 0 extra tokens. Bifrost looks for a dead caller every 0.5 s, so 1.0 s fell exactly on a check. Trying 0.8 to 1.6 s showed a saw-tooth from 0 to 11 extra tokens. The clean result was luck.

**Choice.** Callers leave at evenly spread moments between 1 and 2 s. Everything was measured again. The first data set is kept in `results/attempts/fixed-hang-up-time`. The gateways that waste did not change.

**Also.** "10 or more extra tokens" mixes two things: noticing half a second late, and never noticing. Results now also count the runs where the whole reply was written, and the restart test uses that count. (Decision 14 replaced the verdicts.)

## 12. Count tokens after the hang-up, and refuse runs that never reached the model
**What went wrong.** The metric was "tokens through the gateway minus tokens with no gateway". OmniRoute scored minus 22. It queues requests, so at 10 in parallel many callers left before the model was called at all. A slow start looked like a good stop.

**Choice.**
1. Extra tokens are now the tokens written after the caller left. For a gateway that starts promptly the two agree within a token or two. The new one cannot reward a slow start.
2. A hang-up that came before the model was called is a failed run. It is repeated up to 5 times, and the number of tries is saved.
3. OmniRoute is measured one request at a time.

## 13. The original claim did not hold
The claim was that *most* self-hosted gateways keep generating after a non-streaming hang-up. Applying the selection rule more completely changed the share twice: 5 of 8, then 6 of 15, then 7 of 18. It is common, and it includes several of the most popular projects, but it is not "most". The page gives the count and does not claim more. Another missed gateway could move it again.

## 14. Changes after a hostile review of the method, made before the final measurement
The reviewer re-ran everything and got the same non-streaming result (6 of the 15 measured then), but showed four real problems.

1. **Verdicts.** A cut-off of 10 tokens put Bifrost (0 to 11, it checks every 0.5 s) on the edge, and gave the same word to a gateway that never stops and one that stops at the next visible token. How late the second kind stops depends only on how long the fake model stays silent. Verdicts now rest on whether the whole reply was written: *never stops*, *sometimes runs on*, *stops late*, *stops*. The non-streaming headline is the same under both schemes.
2. **Warm and cold were mixed.** Kong's setting leaks on cold starts and not after a warm-up. The main test now warms every path up equally (60 requests), shuffles the order, and spreads runs over 3 container starts. `hangup restarts` tests cold starts only.
3. **Three ways to leave are one on the network.** All close the connection the same way. The page says so, and does not present them as independent samples.
4. **`verify` accepted false data.** Every token time is now saved and the main number is recomputed from them. Paths, versions, images and settings must match `targets.py`, and both controls must stop at once.

**Best argument against.** Changing verdicts late can look like steering. The raw data, the old rule (decision 6) and the reason are all here, so a reader can apply the old rule.

## 15. Paths measured again or added after the final full run
`hangup verify` rejected two paths, and a review led to four more.

- **FreeLLMAPI:** 99 of 270 runs were refused by its default limit of 120 requests a minute. The documented `PROXY_RATE_LIMIT_RPM` was raised.
- **agentgateway:** in one run the test's own caller left 139 ms late (limit 100 ms), and two runs near it show 4 extra tokens. That points to a short stall on the test machine.
- **9router:** 0.6.5 replaced 0.5.35 (see decision 3).
- **magpie, Claude Code Router, AIClient2API:** added (see decision 3).

**Options for the first two.** Loosen the check, drop single runs, or measure the whole path again. **Choice.** Measure the whole path again with `hangup run --targets ... --redo "reason"`. The replaced files stay in `results/attempts/replaced/`, and `env.json` lists every such path and why.

**What would change it.** If agentgateway showed extra tokens again, the first result would be the gateway's own.

One of 20 cold starts of Claude Code Router also failed, because Docker had not listed its port yet. The runner now waits for the port, and all 20 starts were measured again.

## 16. Corrections after the final review
A second independent recomputation from the raw files matched every published number. These points were corrected or are stated here.

- **Selection.** The page said the rule was fixed in advance. One condition (no external database or Redis) was added later and leaves out five projects. If all five were tested, the count could be anywhere from 7 to 12 of 23. The page and README now say so.
- **Non-default conditions.** Bifrost ran with `enforce_auth_on_inference: false`, because its key check needs a separate setup step. FreeLLMAPI ran with a higher request limit. Both are now named next to the results.
- **Real engine.** It ran four times. Attempt 1 is in decision 10. Attempts 2 and 3 were replaced because paths were added or 9router changed version; all three later runs say "confirmed". All are in `results/real/`. The column "engine kept busy" was removed: its median for one path moved between 4.8 and 7.5 s from run to run. The raw values stay in the files. The test covers 4 of the 7 gateways that never stop.
- **Cold starts.** All 20 starts of a path use the same shuffled order of requests. Versions and image digests were added to those files afterwards, from the pinned list that was used to run them.
- **Trials without saved raw data:** the minus 22 of OmniRoute (decision 12), the range that revealed Bifrost's timer (decision 11), and the six extra Kong starts (decision 9). They led to better methods, and no published number depends on them.
- **A smaller stall was kept.** One Higress run with 2 extra tokens shows the same bunching as the agentgateway stall, but its caller left only 72 ms late, inside the 100 ms limit. The verdict is the same with or without it.

## 17. A project with the same name and question was published hours earlier
**Evidence.** [openbenchwork/hangup](https://github.com/openbenchwork/hangup) became public on 27 Dec 2026 at 19:26 UTC. The first commit here is from 21:54 UTC. It was found only in the third review, after the results here were complete. It covers non-streaming hang-ups for LiteLLM, MLflow, Portkey, Bifrost, Envoy, nginx and Traefik.

**Does the stop rule apply?** The rule: stop if a published comparison covers 5 or more self-hosted gateways for non-streaming hang-ups.
- **Yes**, if every product it calls an "LLM gateway" counts: 7.
- **No**, under the selection already recorded here (decision 3, "primarily an API or AI gateway"): 3, or 4 with MLflow. Envoy, nginx and Traefik are general proxies. Traefik and MLflow had been excluded here on that ground (decision 3) before this project was found.

**Options.** (1) Stop, and keep the results as a write-up. (2) Continue, claiming nothing the other project already shows. **Choice: 2.** The definition predates the evidence. This is a judgement call, not a clear pass.

**Best argument against.** Decision 1 refused a similar argument ("CLIs are not frameworks"), although that idea also had a written definition of its key word. The two decisions are not consistent: applied as strictly as in decision 1, the rule would have stopped this project too. Also, Kong and APISIX count here as API gateways, so Traefik arguably should too, and with MLflow that makes 5. A strict reader can fairly disagree, so `hangup kill-test` prints both counts.

**Changed.** The claims that non-streaming tests and LiteLLM's setting are new were wrong and are gone. What remains new, as far as the searches show: 15 more gateways, the nginx setting on Kong and APISIX, leaving before the first visible token, cold starts, and one *non-streaming* comparison of several gateways on a real engine (llama.cpp). Real engines were used before: Sorami compared LiteLLM and Bifrost on vLLM and SGLang, streaming only, and [#56017](https://github.com/BerriAI/litellm/issues/56017) measured LiteLLM alone with vLLM, both ways.

**What would change it.** A decision that 15 more gateways and the extra tests are not enough to justify a second project. Contributing them to the other project would then be the better use.

## 18. Named HangUp Bench
**Options.** `hangup`, which another project already uses for the same question, or a name of its own. **Choice.** The repository and package are `hangup-bench`; the command stays `hangup`, because it is short. **What would change it.** If both tools need to be installed side by side, the command should be renamed too.
