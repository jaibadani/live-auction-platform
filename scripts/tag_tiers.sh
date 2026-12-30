#!/usr/bin/env bash
# Tag each finished tier at its merge commit on main and push the tags.
# Safe to run again: tags that already exist are left alone.
set -euo pipefail
git fetch --quiet origin main --tags
for tier in 1 2 3 4 5 6; do
  tag="tier-$tier"
  [ "$tier" = 6 ] && tag="v1.0.0"
  commit=$(git log origin/main --merges --format=%H --grep="^Tier $tier: " -n 1)
  [ -n "$commit" ] || continue
  if git rev-parse -q --verify "refs/tags/$tag" >/dev/null; then
    echo "$tag exists"
  else
    git tag -a "$tag" "$commit" -m "$(git log -1 --format=%s "$commit")"
  fi
  git push --quiet origin "refs/tags/$tag" && echo "$tag pushed"
done
