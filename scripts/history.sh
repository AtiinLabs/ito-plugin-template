#!/usr/bin/env bash
set -euo pipefail

state_ref=refs/heads/published
initialized_ref=refs/tags/ito-publication-initialized

fail() { printf '%s\n' "$1" >&2; exit 1; }

remote_git() {
  git -c credential.helper= -c 'credential.helper=!gh auth git-credential' "$@"
}

remote_tip() {
  local result sha ref rc
  if result=$(remote_git ls-remote --exit-code origin "$1"); then
    IFS=$'\t' read -r sha ref <<< "$result"
    [[ "$ref" == "$1" && "$sha" =~ ^[0-9a-f]{40}$ ]] || fail "Unexpected response for $1."
    printf '%s\n' "$sha"
  else
    rc=$?
    [[ "$rc" -eq 2 ]] || fail "Could not read $1."
    # Exit 2 is the only confirmed absence. An empty result represents no branch.
  fi
}

history_tip() {
  local refs rc sha ref state='' marker=''
  if refs=$(remote_git ls-remote --refs --exit-code origin "$state_ref" "$initialized_ref"); then
    while IFS=$'\t' read -r sha ref; do
      [[ "$sha" =~ ^[0-9a-f]{40}$ ]] || fail 'Invalid publication ref response.'
      case "$ref" in
        "$state_ref") [[ -z "$state" ]] || fail 'Duplicate publication branch.'; state=$sha ;;
        "$initialized_ref") [[ -z "$marker" ]] || fail 'Duplicate publication marker.'; marker=$sha ;;
        *) fail 'Unexpected publication ref.' ;;
      esac
    done <<< "$refs"
    [[ -n "$state" && -n "$marker" ]] || fail 'Publication history is incomplete. Restore the missing ref before publishing again; see README.'
    printf '%s\n' "$state"
  else
    rc=$?
    [[ "$rc" -eq 2 ]] || fail 'Could not read publication history refs.'
  fi
}

read_ledger() {
  local revision
  revision=$(history_tip)
  if [[ -n "$revision" ]]; then
    # Fetch only the ledger at the observed commit, not the accumulated packages.
    gh api -H 'Accept: application/vnd.github.raw+json' \
      "repos/$GITHUB_REPOSITORY/contents/history.json?ref=$revision"
  else
    printf '%s\n' '{"schema":1,"releases":{}}'
  fi
}

require_current_default() {
  local branch tip
  branch=$(gh api "repos/$GITHUB_REPOSITORY" --jq .default_branch)
  [[ -n "$branch" && "$GITHUB_REF" == "refs/heads/$branch" ]] || fail 'Publish from the default branch.'
  [[ "$GITHUB_REF" != "$state_ref" ]] || fail 'The generated published branch cannot be the default branch.'
  tip=$(remote_tip "$GITHUB_REF")
  [[ "$tip" == "$GITHUB_SHA" ]] || fail 'The default branch has moved. Start a new publish run.'
}

load() {
  local destination=$1 base
  require_current_default
  base=$(history_tip)
  if [[ -n "$base" ]]; then
    remote_git fetch --depth=1 --no-tags origin "$base"
    mkdir "$destination"
    git archive "$base" | tar -x -C "$destination"
  fi
  printf 'base=%s\n' "$base" >> "$GITHUB_OUTPUT"
}

save() (
  local snapshot=$1 destination=$2 base tree saved
  cd "$snapshot"
  [[ -f history.json && -f site/index.json && -f site/index.min.json ]] || fail 'Incomplete publication snapshot.'
  git init --quiet
  git remote add origin "$GITHUB_SERVER_URL/$GITHUB_REPOSITORY.git"
  require_current_default
  base=$(history_tip)
  [[ "$base" == "$HISTORY_BASE" ]] || fail 'Publication history changed. Start a new publish run.'
  git add -- history.json site
  tree=$(git write-tree)
  local -a commit_args=("$tree")
  if [[ -n "$base" ]]; then
    remote_git fetch --depth=1 --no-tags origin "$base"
    commit_args+=(-p "$base")
  fi
  if [[ -n "$base" && "$tree" == "$(git rev-parse "$base^{tree}")" ]]; then
    saved=$base
  else
    saved=$(git -c user.name='GitHub Actions' -c user.email='41898282+github-actions[bot]@users.noreply.github.com' \
      commit-tree "${commit_args[@]}" -m "Prepare plugin feed from $GITHUB_SHA")
    require_current_default
    if [[ -n "$base" ]]; then
      # The new commit is a direct child of base. An exact lease also refuses a concurrent deletion.
      remote_git push --force-with-lease="$state_ref:$base" origin "$saved:$state_ref" ||
        printf '%s\n' 'Push was not acknowledged. Checking the saved ref before proceeding.' >&2
    else
      # Either both refs are created or neither is. The tag is not a deployment marker.
      remote_git push --atomic --force-with-lease="$state_ref:" --force-with-lease="$initialized_ref:" \
        origin "$saved:$state_ref" "$saved:$initialized_ref" ||
        printf '%s\n' 'Push was not acknowledged. Checking the saved refs before proceeding.' >&2
    fi
  fi
  [[ "$(history_tip)" == "$saved" ]] || fail 'Could not confirm saved publication history. Start a new publish run.'
  mkdir "$destination"
  git archive "$saved" site | tar -x -C "$destination"
  printf 'revision=%s\n' "$saved" >> "$GITHUB_OUTPUT"
  printf 'Publication state saved at %s. Pages deployment is a separate step.\n' "$saved"
)

case "${1:-}" in
  load) load "$2" ;;
  ledger) read_ledger ;;
  save) save "$2" "$3" ;;
  guard)
    require_current_default
    tip=$(history_tip)
    [[ -n "$tip" && "$tip" == "$HISTORY_REVISION" ]] || fail 'The snapshot is not the latest saved history.'
    ;;
  *) fail 'Usage: history.sh load DIR | ledger | save SNAPSHOT PAGES_DIR | guard' ;;
esac
