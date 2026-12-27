#!/usr/bin/env bash
# Run the tools' tests against the oldest zcap-python they claim to support.
# Until that version is on PyPI, the wheel built from this checkout stands in.
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$root"

lower=$(python3 scripts/zcap_lower_bound.py)
for tool in capabilities/*/; do
  uv build --wheel --package "zcap-$(basename "$tool")" --out-dir "$work/dist"
done

status=$(curl -sS -o /dev/null -w '%{http_code}' \
  "https://pypi.org/pypi/zcap-python/$lower/json")
case "$status" in
  200)
    echo "testing against zcap-python $lower from PyPI"
    ;;
  404)
    echo "::notice::zcap-python $lower is not on PyPI yet; testing the local wheel"
    uv build --wheel --package zcap-python --out-dir "$work/dist"
    ;;
  *)
    echo "cannot ask PyPI about zcap-python $lower (HTTP $status)" >&2
    exit 1
    ;;
esac

uv export --locked --all-packages --all-groups --no-hashes --no-emit-workspace \
  -o "$work/constraints.txt" >/dev/null
uv venv "$work/venv"
# Fails if neither PyPI nor the local wheel provides exactly the lower bound.
uv pip install --python "$work/venv/bin/python" \
  --constraints "$work/constraints.txt" --find-links "$work/dist" \
  "$work"/dist/zcap_{calctl,clickupctl,mailctl,taskctl,wactl}-*.whl \
  "zcap-python==$lower" pytest
# These snapshots hold help texts of the library's Google preset, which a newer
# version may improve. The normal test run compares them.
"$work/venv/bin/python" -m pytest -q capabilities/*/tests \
  --ignore=capabilities/calctl/tests/test_agent_context_snapshot.py \
  --ignore=capabilities/mailctl/tests/test_agent_context_snapshot.py \
  --ignore=capabilities/taskctl/tests/test_agent_context_snapshot.py
