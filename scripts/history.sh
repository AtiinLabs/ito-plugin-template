#!/usr/bin/env bash
set -euo pipefail

state_ref=refs/heads/published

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

require_current_default() {
  local branch tip
  branch=$(gh api "repos/$GITHUB_REPOSITORY" --jq .default_branch)
  [[ -n "$branch" && "$GITHUB_REF" == "refs/heads/$branch" ]] || fail 'Publish from the default branch.'
  tip=$(remote_tip "$GITHUB_REF")
  [[ "$tip" == "$GITHUB_SHA" ]] || fail 'The default branch has moved. Start a new publish run.'
}

load() {
  local destination=$1 base
  require_current_default
  base=$(remote_tip "$state_ref")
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
  base=$(remote_tip "$state_ref")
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
    # Normal push only: do not overwrite a concurrently changed history ref.
    remote_git push origin "$saved:$state_ref"
  fi
  mkdir "$destination"
  git archive "$saved" site | tar -x -C "$destination"
  printf 'revision=%s\n' "$saved" >> "$GITHUB_OUTPUT"
  printf 'Publication state saved at %s. Pages deployment is a separate step.\n' "$saved"
)

case "${1:-}" in
  load) load "$2" ;;
  save) save "$2" "$3" ;;
  guard)
    require_current_default
    tip=$(remote_tip "$state_ref")
    [[ -n "$tip" && "$tip" == "$HISTORY_REVISION" ]] || fail 'The snapshot is not the latest saved history.'
    ;;
  *) fail 'Usage: history.sh load DIR | save SNAPSHOT PAGES_DIR | guard' ;;
esac
