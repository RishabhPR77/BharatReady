#!/usr/bin/env bash
# Offers the tested repairs as a pull request. It must not hide the result of the check.
set -euo pipefail

message=$("$RUNNER_TEMP/bharatready-venv/bin/bharatready" pull-request "$BR_JSON" \
  --base="$BR_BASE" --commit="$GITHUB_SHA" --root="$GITHUB_WORKSPACE" \
  --source-dir="${BR_SOURCE_DIR:-.}" --name="$BR_NAME" --report-url="$BR_REPORT_URL" 2>&1) ||
  message="::warning::$message"
echo "$message"
