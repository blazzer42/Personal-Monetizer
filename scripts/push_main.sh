#!/usr/bin/env bash
# Commits the given paths to main and pushes, retrying on races with other workflows.
set -euo pipefail
msg="$1"; shift
git add -A -- "$@" 2>/dev/null || true
if git diff --cached --quiet; then echo "nothing to commit"; exit 0; fi
git commit -q -m "$msg"
for i in 1 2 3 4 5; do
  if git push -q origin HEAD:main; then exit 0; fi
  git pull -q --rebase origin main || { git rebase --abort || true; git pull -q --no-rebase -X ours origin main; }
  sleep $((i * 3))
done
echo "push failed" >&2; exit 1
