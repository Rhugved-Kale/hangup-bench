#!/usr/bin/env bash
# Every check that needs no long run. Exits non-zero on the first failure.
set -euo pipefail
cd "$(dirname "$0")/.."

step() { printf '\n== %s\n' "$*"; }
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

step "lint"
uv run --locked ruff check .
uv run --locked ruff format --check .

step "tests"
uv run --locked pytest -q

step "clean install from a built wheel"
uv build -q -o "$tmp/dist"
if tar tzf "$tmp"/dist/*.tar.gz | sed 's|^[^/]*/||' |
  grep -vE '^(hangup/|tests/|README.md$|LICENSE$|pyproject.toml$|PKG-INFO$|\.gitignore$)'; then
  echo "unexpected files in the source package" && exit 1
fi
uv venv -q --python 3.12 "$tmp/venv"
uv pip install -q --python "$tmp/venv/bin/python" "$tmp"/dist/*.whl
"$tmp/venv/bin/hangup" --help >/dev/null
"$tmp/venv/bin/hangup" verify

step "saved results"
uv run --locked hangup kill-test --check
uv run --locked hangup verify
uv run --locked hangup site --check
uv run --locked hangup real --check
uv run --locked hangup restarts --check

step "small benchmark"
uv run --locked hangup quick --out "$tmp/quick"

printf '\nALL CHECKS PASSED\n'
