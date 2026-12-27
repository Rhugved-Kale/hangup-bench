#!/usr/bin/env bash
# Follow the README from a new clone and require the main result in under 5 minutes.
# Usage: scripts/fresh_clone.sh [repo URL or path]   (default: this repo's committed state)
set -euo pipefail
repo=${1:-$(cd "$(dirname "$0")/.." && pwd)}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
start=$(date +%s)

git clone -q "$repo" "$tmp/hangup"
cd "$tmp/hangup"
uv run hangup quick

took=$(($(date +%s) - start))
echo "fresh clone took ${took} s"
[ "$took" -lt 300 ]
