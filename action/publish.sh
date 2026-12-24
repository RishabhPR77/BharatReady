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
