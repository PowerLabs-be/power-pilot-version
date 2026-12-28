#!/usr/bin/env bash
# Open an issue when Home Assistant has a newer Supervisor than our own one. Called
# by .github/workflows/update.yml. Without our own Supervisor there is never news.
# When issues are switched off in the settings of this repository, this fails, and
# GitHub sends an email about that.
set -euo pipefail

news=$(mktemp)
python3 "$(dirname "$0")/generate.py" --news > "$news"
if [[ ! -s "$news" ]]; then
  echo "No news"
  exit 0
fi

title=$(head -n 1 "$news")
tail -n +2 "$news" | tee -a "$GITHUB_STEP_SUMMARY"
if ! known=$(gh issue list --state all --search "in:title \"$title\"" --json title --jq '.[].title'); then
  echo "::error::$title. Issues are switched off, see the summary for what to do."
  exit 1
fi
# Once for each version, so closing it means "I know"
if grep -Fxq "$title" <<< "$known"; then
  echo "There is an issue already"
  exit 0
fi
gh issue create --title "$title" --body-file <(tail -n +2 "$news")
