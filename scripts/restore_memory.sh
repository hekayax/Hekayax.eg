#!/usr/bin/env bash
set -euo pipefail

ALLOW_DOWNGRADE=""
if [ "${1:-}" = "--allow-downgrade" ]; then
  ALLOW_DOWNGRADE="--allow-downgrade"
fi

echo "Fetching memory-backup branch from origin..."
git fetch origin memory-backup:refs/remotes/origin/memory-backup

TMP_SNAP=$(mktemp -d)
trap 'rm -rf "$TMP_SNAP"' EXIT

echo "Extracting origin/memory-backup snapshot into temporary staging directory..."
git archive origin/memory-backup memory/ | tar -x -C "$TMP_SNAP"

echo "Validating snapshot coherence and comparing against current memory/..."
python3 scripts/safe_restore_memory.py --backup-dir "$TMP_SNAP/memory" --current-dir memory $ALLOW_DOWNGRADE

git config user.name "HekayaX Editorial Bot"
git config user.email "bot@hekayax.local"
git add -A memory/
if ! git diff --cached --quiet; then
  git commit -m "chore(recovery): safely restore memory/ from memory-backup [skip ci]"
  echo "Safe restore commit created. Push with: git push origin HEAD"
else
  echo "Memory already matches memory-backup."
fi
