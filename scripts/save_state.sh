#!/usr/bin/env bash
# 只提交 state/ 的变化；两个任务写不同文件，冲突时 rebase 重试
set -euo pipefail
mkdir -p state
git add state
git diff --cached --quiet && exit 0
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git commit -qm "state: $(date -u +%FT%H:%MZ)"
for i in 1 2 3 4 5; do
  git pull -q --rebase origin "$GITHUB_REF_NAME" && git push -q origin "HEAD:$GITHUB_REF_NAME" && exit 0
  sleep $((i * 3))
done
echo "状态保存失败" >&2; exit 1
