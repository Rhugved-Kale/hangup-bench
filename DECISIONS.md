# Decisions

## 1. Dropped the first idea and switched to HangUp
**Context.** The first idea was a map of which agent frameworks run a tool call whose arguments were cut off. Its rule, written in advance: switch if a published comparison covering 6 or more frameworks exists.

**Evidence.** [agent-faultbench](https://github.com/simin-yuan/agent-faultbench) (`suites/cutoff`, first published Oct 2026) sends the same cut-off call from a fake server to 7 clients: LangGraph, LangGraph.js, OpenAI Agents SDK, smolagents, Codex CLI, Hermes Agent and NeMo Agent Toolkit. Semantic Kernel is measured in the same repo. Saved in `results/kill-test/first-idea-prior-art.json`.

**Options.**
1. Continue, arguing that CLIs are not frameworks and Python and JS are one. That gives fewer than 6 in the table.
2. Continue with a narrower claim: all cut positions, 12 frameworks, which guard works.
3. Switch.

**Choice: 3.** Option 1 reinterprets the rule after seeing the evidence. Option 2 has real merit, because that work uses one cut point and covers only 3 of the 12 planned frameworks, but the rule has no such exception. The other half of the kill test (running all 12 frameworks) was not run, because one condition is enough to switch.

**Best argument against.** The cut-position sweep and the guard comparison would still have been new.

**What would change it.** A deliberate decision to accept a narrower contribution that builds on agent-faultbench.

## 2. HangUp goes ahead: prior art is narrower
The closest measurement found is [Sorami, Oct 2026](https://sorami.com.au/research/llm-tokens-after-cancel/): LiteLLM and Bifrost, real vLLM and SGLang, streaming requests only. No comparison was found for non-streaming hang-ups. That study is the cross-check for the streaming numbers here.

## 3. Which gateways
**Rule, fixed before measuring:** open source, primarily an API or AI gateway, 5,000+ GitHub stars, stable release in the last 12 months, not archived, runs on a laptop from a public image without an account.

**Included:** LiteLLM, New API, Kong, APISIX, Portkey, Bifrost, Higress, agentgateway.
**Excluded:** One API (last stable release Feb 2025), TensorZero (archived), Envoy-based Agent Router, any-llm, LLM Gateway, GoModel, Helicone, Olla (under 5,000 stars), MLflow (a gateway is one feature of a larger product).

**What would change it.** A lower star cut-off would add more. Each gateway is one entry in `hangup/targets.py`.

## 4. Gateways in Docker, model and client on the host
**Options.** (a) Everything on the host: four gateways have no simple macOS binary. (b) Everything inside one Docker network: harder to run and debug. (c) Gateways in Docker, the rest on the host.

**Choice: c**, plus a control. Docker's port forwarding could hide or delay a hang-up, so a plain TCP relay (`socat`) runs in Docker as its own path. If the relay added tokens, Docker would be to blame and the results would be invalid.

## 5. Kill test for HangUp: continue
3 runs per exit, non-streaming: 5 of 8 gateways wrote about 81 tokens nobody would read (LiteLLM, New API, Kong, APISIX, Portkey). Bifrost, Higress and agentgateway stopped. The rule needed 2 of 5. Raw data in `results/kill-test/hangup/`; prior art in `results/kill-test/hangup-prior-art.json`. Recheck with `uv run hangup kill-test --check`.

## 6. What counts as "wastes" (fixed before the 30-run measurement)
A path *wastes* in a mode if its median is 10 or more extra tokens (half a second of writing). It *sometimes* wastes if only its maximum is. Timing noise is 1 to 2 tokens. The median and the full range are always shown, so a reader can apply another threshold.

## 7. A third mode: streaming, leaving before the first visible token
**Why.** Users often press Stop while nothing has appeared yet. A gateway that only notices a dead caller when it next writes will not notice then. The fake model writes 40 hidden tokens first, like a model that is thinking.

## 8. Settings tested as fixes
Tested only where a setting was found: LiteLLM `cancel_on_disconnect` (documented for this purpose), and nginx's `lua_check_client_abort` on Kong and APISIX (generic nginx directive, added through each project's documented injection mechanism, not a setting either project recommends for this). No setting was found for New API or Portkey.
