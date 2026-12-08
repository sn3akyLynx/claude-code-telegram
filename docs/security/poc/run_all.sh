#!/usr/bin/env bash
# Run every offline security PoC against a source tree and summarise.
#
#   docs/security/poc/run_all.sh            # current checkout
#   docs/security/poc/run_all.sh /path/to/baseline-worktree
#       (e.g. `git worktree add <dir> 1f76590`; the checkout's own venv/Poetry
#        environment is reused via PYTHONPATH, run from the repo with the venv)
#
# Exit status of each PoC: 0 mitigated, 1 vulnerable (attack reproduced),
# 2 harness error. All PoCs use temp dirs, fake credentials and loopback only.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../../.." && pwd)"
TREE="$(cd "${1:-$REPO}" && pwd)"
PY=(poetry --directory "$REPO" run python)
status=0
for poc in "$HERE"/poc_f*.py; do
  name="$(basename "$poc" .py)"
  out="$(cd "$TREE" && PYTHONPATH="$TREE" timeout 120 "${PY[@]}" "$poc" 2>/dev/null)"
  rc=$?
  verdict="$(printf '%s\n' "$out" | grep '^VERDICT:' | tail -1)"
  printf '%-34s rc=%s %s\n' "$name" "$rc" "${verdict:-<no verdict>}"
  [ "$rc" -ne 0 ] && status=1
done
exit $status
