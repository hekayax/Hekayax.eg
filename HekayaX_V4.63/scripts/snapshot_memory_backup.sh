#!/usr/bin/env bash
# V4.62 (بند 3): تحديث فرع memory-backup من **كل** تشغيل (حتى الفاشل)، مش من evolve بس.
# السبب: الفرع كان بيوصل يوم كامل متأخر، فالتشغيلات اللي بتفشل كانت بتسيب أثر مفقود
# (سجل التدقيق اللي كان فيه أسباب فشل المزوّدين ضاع).
# سجل التدقيق على main بيتكوميت من خطوة safe_git_push العادية — وده بيضمن إن النسخة الاحتياطية
# الكاملة (اللي restore_memory.sh بيقرأ منها) حديثة برضه.
set -euo pipefail

BRANCH="${GITHUB_REF_NAME:-main}"
MSG="backup(memory): snapshot $(date -u +%Y-%m-%dT%H:%MZ) [skip ci]"

if [ ! -d memory ]; then
  echo "No memory/ directory — nothing to snapshot."
  exit 0
fi

git config user.name "HekayaX Editorial Bot"
git config user.email "bot@hekayax.local"

TMP_SNAP=$(mktemp -d)
trap 'rm -rf "$TMP_SNAP"' EXIT
cp -r memory/. "$TMP_SNAP/"

# نحاول 3 مرات: دفعتين متوازيتين على نفس الفرع ممكن تتصادم.
for attempt in 1 2 3; do
  if git ls-remote --exit-code --heads origin memory-backup >/dev/null 2>&1; then
    git fetch --depth=5 origin memory-backup:memory-backup >/dev/null 2>&1 || true
    git checkout -f memory-backup >/dev/null 2>&1 || { echo "checkout memory-backup failed"; exit 1; }
    git reset --hard origin/memory-backup >/dev/null 2>&1 || true
  else
    git checkout --orphan memory-backup >/dev/null 2>&1
    git rm -rf . >/dev/null 2>&1 || true
  fi

  mkdir -p memory
  rm -rf memory
  mkdir -p memory
  cp -r "$TMP_SNAP/." memory/
  # أمان: أي ملف توكن مايدخلش الأرشيف (الـtar مايحترمش .gitignore).
  rm -f memory/.fb_page_token.json memory/*.token.json memory/*_token.json 2>/dev/null || true
  tar --exclude='.fb_page_token.json' --exclude='*.token.json' --exclude='*_token.json' \
      -czf memory_latest.tar.gz memory/

  git add -A memory/ memory_latest.tar.gz
  if git diff --cached --quiet; then
    echo "memory-backup already up to date."
    git checkout -f "$BRANCH" >/dev/null 2>&1 || true
    exit 0
  fi
  git commit -m "$MSG" >/dev/null
  if git push origin memory-backup >/dev/null 2>&1; then
    echo "memory-backup refreshed (attempt $attempt)."
    git checkout -f "$BRANCH" >/dev/null 2>&1 || true
    exit 0
  fi
  echo "push attempt $attempt failed — retrying after re-fetch"
  sleep 3
done

git checkout -f "$BRANCH" >/dev/null 2>&1 || true
echo "WARN: memory-backup refresh failed after 3 attempts"
exit 1
