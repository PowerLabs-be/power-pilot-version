#!/usr/bin/env bash
# Put the changed files in a pull request. Called by .github/workflows/update.yml
# with a file that describes the changes; CHANNEL, PART, VERSION and WITHDRAW are
# the values from the form, empty for the daily update.
set -euo pipefail
changes=$1

if git diff --quiet; then
  echo "Nothing to change"
  exit 0
fi

if [[ -z "$VERSION" ]]; then
  branch=update/home-assistant
  title="Take over new versions from Home Assistant"
elif [[ "$WITHDRAW" == true ]]; then
  branch="release/$CHANNEL-$PART"
  title="Withdraw a bad $PART version, offer $VERSION instead"
  [[ "$PART-$VERSION" != supervisor-none ]] ||
    title="Withdraw our own supervisor version, offer the official one instead"
elif [[ "$PART" == supervisor ]]; then
  branch="release/$CHANNEL-$PART"
  title="Give $CHANNEL our own supervisor $VERSION"
  [[ "$VERSION" != none ]] || title="Give $CHANNEL the official supervisor again"
else
  branch="release/$CHANNEL-$PART"
  title="Release $PART $VERSION on $CHANNEL"
fi

body=$(mktemp)
cat - "$changes" > "$body" <<'EOF'
**Merging this sends it to every device on the channel.**
The checks already passed once. If GitHub asks for it, click "Approve workflows to run" so they run on this pull request too.

EOF

git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git switch --quiet --create "$branch"
git commit --quiet --all --message "$title"
gh auth setup-git

# A release of the same bad version can still be open for another channel, with
# green checks from before. Merged after this one, it would bring that version back.
if [[ "$WITHDRAW" == true ]]; then
  bad=$(jq -r --arg part "$PART" '.withdrawn[$part][-1]' power-pilot.json)
  for name in stable beta dev; do
    other="release/$name-$PART"
    [[ "$other" != "$branch" ]] || continue
    git fetch --quiet --depth 1 origin "$other" 2> /dev/null || continue
    offers=$(git show FETCH_HEAD:power-pilot.json |
      jq -r --arg name "$name" --arg part "$PART" '.channels[$name][$part]')
    [[ "$offers" == "$bad" ]] || continue
    for number in $(gh pr list --head "$other" --state open --json number --jq '.[].number'); do
      gh pr close "$number" --comment "$PART $bad is bad, it is being withdrawn. Release another version here."
    done
  done
fi

# The daily update proposes the same thing only once, so closing it means "not now".
if [[ -z "$VERSION" ]] && git fetch --quiet --depth 1 origin "$branch" 2> /dev/null &&
  git diff --quiet FETCH_HEAD HEAD; then
  echo "Already proposed"
  exit 0
fi

git push --quiet --force origin "HEAD:refs/heads/$branch"
number=$(gh pr list --head "$branch" --state open --json number --jq '.[0].number // empty')
if [[ -n "$number" ]]; then
  gh pr edit "$number" --title "$title" --body-file "$body"
elif ! gh pr create --base master --head "$branch" --title "$title" --body-file "$body"; then
  # Settings can forbid this for workflows. Everything is ready, only the click is missing
  link="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/compare/master...$branch?expand=1"
  echo "The change is ready. Open the pull request yourself: $link" >> "$GITHUB_STEP_SUMMARY"
  echo "::error::The change is ready, but a workflow may not open a pull request here. Open it yourself: $link"
  exit 1
fi
