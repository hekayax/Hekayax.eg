#!/usr/bin/env bash
set -euo pipefail
# V4.78 (بند ٧٣): جذر الريبو على PYTHONPATH عشان سكربتات الدمج تستورد core من scripts/.
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PYTHONPATH="$REPO_ROOT${PYTHONPATH:+:$PYTHONPATH}"


COMMIT_MSG="${1:-chore(studio): update state [skip ci]}"
BRANCH="${GITHUB_REF_NAME:-main}"

# V4.64 (بند ٣): لو التوكن الأساسي رجّع 401/403 (انتهى/اتشال) بنجرّب GH_PAT_BACKUP تلقائياً.
TOKEN_PRIMARY="${GH_TOKEN:-${GITHUB_TOKEN:-}}"
TOKEN_BACKUP="${GH_PAT_BACKUP:-}"
if [ -n "$TOKEN_PRIMARY" ]; then
  export GH_TOKEN="$TOKEN_PRIMARY"
elif [ -n "$TOKEN_BACKUP" ]; then
  export GH_TOKEN="$TOKEN_BACKUP"
fi

use_backup_token() {
  if [ -z "$TOKEN_BACKUP" ] || [ "$GH_TOKEN" = "$TOKEN_BACKUP" ]; then
    return 1
  fi
  echo "WARN: التوكن الأساسي اترفض (401/403) — التحويل للتوكن الاحتياطي GH_PAT_BACKUP." >&2
  export GH_TOKEN="$TOKEN_BACKUP"
  return 0
}

git config user.name "HekayaX Editorial Bot"
git config user.email "bot@hekayax.local"

ADD_TARGETS=()
[ -d memory ] && ADD_TARGETS+=(memory/)
[ -d queue ] && ADD_TARGETS+=(queue/)
if [ "${#ADD_TARGETS[@]}" -eq 0 ]; then
  echo "No state directories found."
  exit 0
fi

# تنظيف أي ملفات .tmp يتيمة (بعد SIGKILL) قبل git add -A
find "${ADD_TARGETS[@]}" -maxdepth 2 -type f -name "*.tmp" -delete 2>/dev/null || true
git add -A -- "${ADD_TARGETS[@]}"

if git diff --cached --quiet; then
  echo "No state changes to commit."
  exit 0
fi

git commit -m "$COMMIT_MSG"

PUSH_OK=0
for i in 1 2 3; do
  git rebase --abort 2>/dev/null || true
  git fetch origin "$BRANCH"
  if git rebase "origin/$BRANCH"; then
    PUSH_OUT=$(git push origin "$BRANCH" 2>&1) && { PUSH_OK=1; break; }
    echo "$PUSH_OUT" >&2
    if echo "$PUSH_OUT" | grep -qiE "401|403|authentication failed|bad credentials"; then
      if use_backup_token && git push origin "$BRANCH"; then
        PUSH_OK=1
        break
      fi
    fi
  else
    CONFLICTS=$(git diff --name-only --diff-filter=U || true)
    if [ -z "$CONFLICTS" ]; then
      git rebase --abort 2>/dev/null || true
      echo "FATAL: rebase failed with no resolvable JSON conflicts." >&2
      exit 1
    fi
    ALL_MERGED=1
    while IFS= read -r cfile; do
      [ -z "$cfile" ] && continue
      # V4.70 (بند هـ): تعارض queue/*.json كان بيروح لفرع الفشل (exit 1) ويفشل 12 تشغيلة في دقيقتين.
      # الحزم ملفات JSON مستقلة، فدمجها بنفس منطق memory/*.json آمن — ولو الدمج فشل بنفشل بصوت عالٍ.
      if [[ "$cfile" == memory/*.json || "$cfile" == queue/*.json ]]; then
        TMP_OURS=$(mktemp)
        TMP_THEIRS=$(mktemp)
        git show ":2:$cfile" > "$TMP_OURS"
        git show ":3:$cfile" > "$TMP_THEIRS"
        if python3 scripts/merge_memory_state.py "$TMP_OURS" "$TMP_THEIRS" "$cfile"; then
          git add -- "$cfile"
        else
          ALL_MERGED=0
        fi
        rm -f "$TMP_OURS" "$TMP_THEIRS"
      else
        echo "FATAL: Unmergeable non-memory conflict on $cfile — failing loudly!" >&2
        ALL_MERGED=0
      fi
    done <<< "$CONFLICTS"

    if [ "$ALL_MERGED" -ne 1 ]; then
      git rebase --abort 2>/dev/null || true
      exit 1
    fi
    if GIT_EDITOR=true git rebase --continue; then
      PUSH_OUT2=$(git push origin "$BRANCH" 2>&1) && { PUSH_OK=1; break; }
      echo "$PUSH_OUT2" >&2
      if echo "$PUSH_OUT2" | grep -qiE "401|403|authentication failed|bad credentials"; then
        if use_backup_token && git push origin "$BRANCH"; then
          PUSH_OK=1
          break
        fi
      fi
    fi
    git rebase --abort 2>/dev/null || true
  fi
  sleep 3
done

if [ "$PUSH_OK" -ne 1 ]; then
  echo "FATAL: git push failed after 3 clean attempts!" >&2
  exit 1
fi
