#!/usr/bin/env bash
set -euo pipefail

# ── Inputs from action.yml (GitHub populates INPUT_* env vars) ──
: "${INPUT_SOURCE_PATH:?source_path is required}"
: "${INPUT_TARGET_LANGUAGES:?target_languages is required}"
OUTPUT_DIR="${INPUT_OUTPUT_DIR:-locales}"
OUTPUT_PATH="${INPUT_OUTPUT_PATH:-}"
DO_COMMIT="${INPUT_COMMIT:-false}"
COMMIT_MSG="${INPUT_COMMIT_MESSAGE:-chore(i18n): update translations via Nativ}"
CREATE_PR="${INPUT_CREATE_PR:-false}"
PR_TITLE="${INPUT_PR_TITLE:-chore(i18n): update translations via Nativ}"
PR_BRANCH="${INPUT_PR_BRANCH:-nativ/translations}"
BOT_EMAIL="bot@usenativ.com"

echo "::group::Nativ Localize"
echo "  source_path:      $INPUT_SOURCE_PATH"
echo "  target_languages: $INPUT_TARGET_LANGUAGES"
echo "  source_language:  ${INPUT_SOURCE_LANGUAGE:-English}"
echo "  file_pattern:     ${INPUT_FILE_PATTERN:-*.json}"
echo "  output:           ${OUTPUT_PATH:-$OUTPUT_DIR}"
echo "::endgroup::"

nativ --version

# The checked out files belong to another user than the one in this container.
git config --global --add safe.directory "$PWD"

# ── Translate ──
CHANGED="$(mktemp)"
STATUS=0
python3 "${NATIV_ACTION_HOME:-}/localize.py" "$CHANGED" || STATUS=$?

# ── Commit / PR ──
if [ "$DO_COMMIT" = "true" ] || [ "$CREATE_PR" = "true" ]; then
  git config user.name "nativ-bot"
  git config user.email "$BOT_EMAIL"

  if [ "$CREATE_PR" = "true" ] && [ -s "$CHANGED" ]; then
    # Reviewers may have corrected translations on the branch. Never replace their work.
    if git fetch --quiet --no-tags --depth=1 origin "$PR_BRANCH" 2>/dev/null &&
       [ "$(git log -1 --format=%ae FETCH_HEAD)" != "$BOT_EMAIL" ] &&
       ! xargs -0 git diff --quiet HEAD FETCH_HEAD -- < "$CHANGED"; then
      echo "::warning::'$PR_BRANCH' has changes by someone else, so this run goes to '$PR_BRANCH-${GITHUB_RUN_NUMBER:-new}'. Merge or delete '$PR_BRANCH' to use it again."
      PR_BRANCH="$PR_BRANCH-${GITHUB_RUN_NUMBER:-new}"
    fi
    git checkout -b "$PR_BRANCH" 2>/dev/null || git checkout "$PR_BRANCH"
  fi

  if [ -s "$CHANGED" ]; then
    xargs -0 git add -- < "$CHANGED"
  fi
  if [ -z "$OUTPUT_PATH" ] && [ -d "$OUTPUT_DIR" ]; then
    git add "$OUTPUT_DIR"
  fi

  if git diff --cached --quiet; then
    echo "No translation changes to commit."
  else
    git commit -m "$COMMIT_MSG"

    if [ "$CREATE_PR" = "true" ]; then
      git push origin "$PR_BRANCH" --force
      echo "::notice::Pushed to branch $PR_BRANCH. Open the pull request on GitHub, or with: gh pr create --head '$PR_BRANCH' --title '$PR_TITLE' --body ''"
    elif [ "$DO_COMMIT" = "true" ]; then
      echo "Changes committed. Push is up to your workflow."
    fi
  fi
fi

# Give the files back to the user the rest of the workflow runs as.
if [ "$(id -u)" = "0" ]; then
  find . -user root -print0 2>/dev/null | xargs -0 -r chown -h --reference=. 2>/dev/null || true
fi

[ "$STATUS" -eq 0 ] && echo "Done!"
exit "$STATUS"
