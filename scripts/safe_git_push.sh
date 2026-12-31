#!/usr/bin/env bash
set -euo pipefail
# V4.78 (بند ٧٣): جذر الريبو على PYTHONPATH عشان سكربتات الدمج تستورد core من scripts/.
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PYTHONPATH="$REPO_ROOT${PYTHONPATH:+:$PYTHONPATH}"


COMMIT_MSG="${1:-chore(studio): update state [skip ci]}"

# V4.86 (بند ٢٢٠): سقف زمني صارم — التشغيل كان بيعلّق ٢٠+ دقيقة في خطوة الـcommit/push
# (fetch/rebase/push بلا timeout)، وبما إن الوركفلو كله على مجموعة concurrency واحدة،
# تشغيل متعلّق واحد بيوقف الكرونات والـdispatches كلها. كل أمر شبكة بقى له timeout،
# وفيه ميزانية كلية للسكربت كله.
SAFE_PUSH_BUDGET_SEC="${SAFE_PUSH_BUDGET_SEC:-240}"
SAFE_PUSH_CMD_TIMEOUT="${SAFE_PUSH_CMD_TIMEOUT:-90}"
_START_TS=$(date +%s)
push_budget_left() {
  echo $(( SAFE_PUSH_BUDGET_SEC - ( $(date +%s) - _START_TS ) ))
}
budget_ok() {
  [ "$(push_budget_left)" -gt 15 ]
}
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
  if ! budget_ok; then
    echo "SAFE_PUSH_TIMEOUT: خلصت ميزانية الدفع (${SAFE_PUSH_BUDGET_SEC}ث) — خروج بفشل واضح بدل تعليق" >&2
    exit 1
  fi
  git rebase --abort 2>/dev/null || true
  timeout "$SAFE_PUSH_CMD_TIMEOUT" git fetch origin "$BRANCH" || { echo "SAFE_PUSH_FETCH_TIMEOUT" >&2; break; }
  if timeout "$SAFE_PUSH_CMD_TIMEOUT" git rebase "origin/$BRANCH"; then
    PUSH_OUT=$(timeout "$SAFE_PUSH_CMD_TIMEOUT" git push origin "$BRANCH" 2>&1) && { PUSH_OK=1; break; }
    echo "$PUSH_OUT" >&2
    if echo "$PUSH_OUT" | grep -qiE "401|403|authentication failed|bad credentials"; then
      if use_backup_token && timeout "$SAFE_PUSH_CMD_TIMEOUT" git push origin "$BRANCH"; then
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
    if GIT_EDITOR=true timeout "$SAFE_PUSH_CMD_TIMEOUT" git rebase --continue; then
      PUSH_OUT2=$(timeout "$SAFE_PUSH_CMD_TIMEOUT" git push origin "$BRANCH" 2>&1) && { PUSH_OK=1; break; }
      echo "$PUSH_OUT2" >&2
      if echo "$PUSH_OUT2" | grep -qiE "401|403|authentication failed|bad credentials"; then
        if use_backup_token && timeout "$SAFE_PUSH_CMD_TIMEOUT" git push origin "$BRANCH"; then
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
