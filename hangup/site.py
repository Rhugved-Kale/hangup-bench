"""Build site/index.html and the README result block from results/, or check they are current."""

import json
from html import escape
from pathlib import Path
from string import Template

from hangup.real import WASTERS
from hangup.targets import ALL

MAIN = Path("results/main/summary.json")
REAL = Path("results/real/summary.json")
RESTARTS = Path("results/restarts/summary.json")
PAGE = Path("site/index.html")
README = Path("README.md")
START, END = "<!-- results:start -->", "<!-- results:end -->"
MODE_TITLES = {
    "non-streaming": "Not streaming",
    "streaming": "Streaming",
    "streaming-early": "Streaming, left while the model was still thinking",
}
REPO = "https://github.com/Rhugved-Kale/hangup-bench"


def _range(c: dict) -> str:
    return f"{c['median']:g} ({c['min']:g} to {c['max']:g})"


def _facts(s: dict, real: dict) -> dict:
    env, count = s["env"], s["gateways"]["non-streaming"]
    wasters = [
        p["modes"]["non-streaming"]
        for p in s["paths"]
        if p["kind"] == "gateway"
        and p["status"] == "scored"
        and p["modes"]["non-streaming"]["verdict"] == "never stops"
    ]
    if any(c["ran_to_end"] != c["n"] for c in wasters):
        raise ValueError("the headline says every reply ran to the end, and one did not")
    confirmed = real["verdict"] == "confirmed"
    first, last = env["hang_up_window_s"]
    return {
        "wastes": count["never stops"],
        "wastes_streaming": s["gateways"]["streaming"]["never stops"],
        "scored": count["scored"],
        "extra": f"{min(c['median'] for c in wasters):g}",
        "tokens": env["tokens"],
        "ms": f"{env['interval_s'] * 1000:g}",
        "after": f"{first:g}",
        "after_end": f"{last:g}",
        "silent": env["silent_tokens"],
        "runs": env["runs_per_cell"],
        "runs_total": env["runs_per_cell"] * 3,
        "starts": env["starts"],
        "warm": env["warm_up_requests"],
        "date": env["date"],
        "hardware": env["hardware"],
        "os": env["os"],
        "docker": env["docker"],
        "aiohttp": env["packages"]["aiohttp"],
        "openai": env["packages"]["openai"],
        "real_wording": "Confirmed on a real engine"
        if confirmed
        else "Not confirmed on a real engine",
    }


def _bar(path: dict, mode: str, tokens: int) -> str:
    c = path["modes"][mode]
    if not c["n"]:
        return "<td>not measured</td>"
    width = min(100.0, 100 * c["median"] / tokens)
    tip = f"The whole reply was written in {c['ran_to_end']} of {c['n']} runs"
    return (
        f'<td title="{tip}"><span class="v">{c["median"]:g}</span>'
        f'<span class="track"><span class="bar" style="width:{width:.1f}%"></span></span>'
        f'<span class="r">{c["verdict"]}, {c["min"]} to {c["max"]}</span></td>'
    )


def _rows(s: dict, kinds: tuple[str, ...]) -> str:
    out = []
    for p in s["paths"]:
        if p["kind"] not in kinds:
            continue
        docs = ALL[p["target"]].docs
        name = f'<a href="{docs}">{escape(p["label"])}</a>' if docs else escape(p["label"])
        head = f'<th scope="row">{name} <small>{escape(p["version"])}</small></th>'
        if p["status"] == "invalid":
            out.append(f'<tr>{head}<td colspan="3">not measured: {escape(p["reason"])}</td></tr>')
        else:
            cells = "".join(_bar(p, m, s["env"]["tokens"]) for m in MODE_TITLES)
            out.append(f"<tr>{head}{cells}</tr>")
    return "\n".join(out)


def _restart_cell(path: dict | None) -> str:
    if not path:
        return "not tested"
    return f"{path['starts_that_ran_on']} of {path['starts']}"


def _fix_rows(s: dict, restarts: dict) -> str:
    by = {p["target"]: p for p in s["paths"]}
    out = []
    for p in s["paths"]:
        if p["kind"] != "fix" or p["status"] != "scored":
            continue
        before = by[ALL[p["target"]].base]["modes"]["non-streaming"]
        now = p["modes"]["non-streaming"]
        name = escape(p["label"].split(" with ")[0])
        out.append(
            f'<tr><th scope="row">{name}</th><td><code>{escape(p["setting"])}</code></td>'
            f"<td>{_range(before)}</td><td>{_range(now)}</td>"
            f"<td>{now['ran_to_end']} of {now['n']}</td>"
            f"<td>{_restart_cell(restarts['paths'].get(p['target']))}</td></tr>"
        )
    return "\n".join(out)


def _restart_note(restarts: dict) -> str:
    """One sentence on the paths that stop by default, and which paths leaked after a restart."""
    paths = restarts["paths"].values()
    leaky = [p for p in paths if p["starts_that_ran_on"]]
    clean = [p for p in paths if not p["starts_that_ran_on"]]
    starts = next(iter(paths))["starts"]
    text = f"{starts} cold starts each, with 6 non-streaming hang-ups as the first requests. "
    if leaky:
        parts = (
            f"{p['label']}: {p['runs_that_ran_on']} of {p['runs']} hang-ups ran to the end, "
            f"in {p['starts_that_ran_on']} of {p['starts']} starts"
            for p in leaky
        )
        text += "; ".join(parts) + ". "
    if clean:
        text += (
            f"No reply ran to the end in {starts} starts: "
            + ", ".join(p["label"] for p in clean)
            + "."
        )
    return text.strip()


def _real_rows(real: dict) -> str:
    return "\n".join(
        f'<tr><th scope="row">{escape(p["label"])}</th><td>{p["median_after"]:g} '
        f"({p['min_after']:g} to {p['max_after']:g})</td></tr>"
        for p in real["paths"]
    )


def render_page(s: dict, real: dict, restarts: dict) -> str:
    template = Template((Path(__file__).parent / "page.html").read_text())
    return template.substitute(
        _facts(s, real),
        repo=REPO,
        rows=_rows(s, ("direct", "relay", "gateway")),
        fix_rows=_fix_rows(s, restarts),
        restart_note=_restart_note(restarts),
        real_rows=_real_rows(real),
    )


def _cell_text(c: dict) -> str:
    return f"{_range(c)}, {c['verdict']}" if c["n"] else "not measured"


def render_readme_block(s: dict, real: dict, restarts: dict) -> str:
    f = _facts(s, real)
    lines = [
        f"**{f['wastes']} of {f['scored']} self-hosted AI gateways let the model keep writing "
        f"after the caller hung up on a non-streaming request.** A test model writes "
        f"{f['tokens']} tokens per reply. All were written, a median of at least "
        f"{f['extra']} of them after the caller had gone. "
        f"When streaming, only {f['wastes_streaming']} of {f['scored']} never stopped.",
        "",
        f"The caller leaves after {f['after']} to {f['after_end']} seconds. Tokens written after "
        "that: median (min to max).",
        "",
        "| Path | Version | " + " | ".join(MODE_TITLES.values()) + " |",
        "|---|---|---|---|---|",
    ]
    for p in s["paths"]:
        cells = (
            [_cell_text(p["modes"][m]) for m in MODE_TITLES]
            if p["status"] == "scored"
            else [f"not measured: {p['reason']}", "", ""]
        )
        if restarts["paths"].get(p["target"], {}).get("starts_that_ran_on"):
            cells[0] += " once warm, **not after a restart** (see below)"
        lines.append(f"| {p['label']} | {p['version']} | " + " | ".join(cells) + " |")
    lines += [
        "",
        "| Verdict | Meaning |",
        "|---|---|",
        "| never stops | the whole reply was written in more than half of the runs |",
        "| stops late | never the whole reply, but 3 or more extra tokens at least once |",
        "| stops | at most 2 extra tokens in every run |",
        "",
        "The last rows each change one setting:",
        "",
        *(
            f"- {p['label'].split(' with ')[0]}: `{p['setting']}`"
            for p in s["paths"]
            if p["kind"] == "fix"
        ),
        "",
        f"Each cell is {f['runs_total']} runs over {f['starts']} container starts, after a "
        f"warm-up, measured on {f['date']} ({f['hardware']}, Docker {f['docker']}). "
        "Settings are the defaults, except that FreeLLMAPI's request limit was raised and "
        "Bifrost's key check was off. Up to 10 requests ran at once. "
        "OmniRoute queues them, so it got one at a time.",
        "",
        "Five projects with over 5,000 stars were left out because they need an external database "
        f"or Redis, so this is {f['wastes']} of the {f['scored']} measured and not a share of all "
        "gateways. [DECISIONS.md](DECISIONS.md#which-gateways) lists them.",
        "",
        "### First requests after a restart",
        "",
        f"{_restart_note(restarts)}",
        "",
        f"### {f['real_wording']}",
        "",
        f"{len(WASTERS)} of the {f['wastes']} gateways that never stop were also tested with "
        "llama.cpp and Qwen2.5 0.5B, without streaming. llama.cpp itself "
        "looks for a closed connection about once a second, so even with no gateway it writes "
        "some tokens after the hang-up:",
        "",
        "| Path | Median (min to max) |",
        "|---|---|",
    ]
    lines += [
        f"| {p['label']} | {p['median_after']:g} ({p['min_after']:g} to {p['max_after']:g}) |"
        for p in real["paths"]
    ]
    return "\n".join(lines)


def _readme_with(block: str) -> str:
    text = README.read_text()
    before, rest = text.split(START)
    return f"{before}{START}\n{block}\n{END}{rest.split(END)[1]}"


def _load() -> tuple[dict, dict, dict]:
    return tuple(json.loads(f.read_text()) for f in (MAIN, REAL, RESTARTS))


def build() -> int:
    data = _load()
    PAGE.parent.mkdir(exist_ok=True)
    PAGE.write_text(render_page(*data))
    README.write_text(_readme_with(render_readme_block(*data)))
    print(f"wrote {PAGE} and the result block in {README}")
    return 0


def check() -> int:
    data = _load()
    stale = []
    if PAGE.read_text() != render_page(*data):
        stale.append(str(PAGE))
    if README.read_text() != _readme_with(render_readme_block(*data)):
        stale.append(str(README))
    print(f"STALE: {', '.join(stale)}" if stale else "OK: page and README match results/")
    return 1 if stale else 0
