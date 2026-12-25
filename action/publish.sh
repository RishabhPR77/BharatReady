#!/usr/bin/env bash
# Writes the job summary, and the pull request comment when there is one to write.
set -euo pipefail
bharatready="$RUNNER_TEMP/bharatready-venv/bin/bharatready"

"$bharatready" summary "$BR_JSON" --report-url="$BR_REPORT_URL" >>"$GITHUB_STEP_SUMMARY"

if [[ -n "$BR_PULL" ]]; then
  # A comment that cannot be posted must not hide the result of the check.
  message=$("$bharatready" comment "$BR_JSON" --name="$BR_NAME" --pull="$BR_PULL" \
    --report-url="$BR_REPORT_URL" 2>&1) || message="::warning::$message"
  echo "$message"
fi

# The website accepts a short-lived token that GitHub signs for this run, so the
# repository needs no password. Nothing here may change the result of the check.
if [[ -n "${BR_DASHBOARD:-}" ]]; then
  site="${BR_DASHBOARD%/}"
  if [[ -z "${ACTIONS_ID_TOKEN_REQUEST_URL:-}" ]]; then
    echo "::notice::Not sent to $site: this run has no id-token: write permission."
  # Headers go through standard input, because a command line is visible to other programs.
  elif token=$(printf 'header = "Authorization: bearer %s"\n' "$ACTIONS_ID_TOKEN_REQUEST_TOKEN" |
    curl -fsS -m 30 --config - "$ACTIONS_ID_TOKEN_REQUEST_URL&audience=$site" | jq -er .value) &&
    # A free server sleeps when nobody uses it, and needs a minute to wake up.
    answer=$(printf 'header = "Authorization: Bearer %s"\n' "$token" |
      curl -sS -m 90 --retry 3 --retry-all-errors --config - -H "Content-Type: application/json" \
        --data-binary "@$BR_JSON" "$site/api/reports"); then
    echo "Dashboard: $(jq -r '.url // .error' <<<"$answer" 2>/dev/null || echo "no usable answer")"
  else
    echo "::warning::The results could not be sent to $site."
  fi
fi
