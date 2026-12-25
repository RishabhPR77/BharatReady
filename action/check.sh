#!/usr/bin/env bash
# Runs the check and records the outcome, so the report is published even on failure.
set -euo pipefail

if [[ ! "$BR_NAME" =~ ^[A-Za-z0-9._-]{1,60}$ ]]; then
  echo "::error::'name' may only contain letters, digits, dots, dashes and underscores."
  exit 1
fi

out="$RUNNER_TEMP/bharatready-$BR_NAME"
rm -rf "$out"
baseline="$RUNNER_TEMP/bharatready-baseline/$BR_NAME/report.json"
fail_on="$BR_FAIL_ON"

args=(--langs="$BR_LANGUAGES" --source="$BR_SOURCE" --max-pages="$BR_MAX_PAGES"
  --wait="$BR_WAIT" --keep="$BR_KEEP" --out="$out")
[[ -n "$BR_COOKIE" ]] && args+=(--cookie="$BR_COOKIE")
[[ -n "${BR_GLOSSARY:-}" ]] && args+=(--glossary="$BR_GLOSSARY")
[[ "${BR_EXPLORE:-false}" == true ]] && args+=(--explore)
[[ "${BR_FIX:-false}" == true ]] && args+=(--fix)
[[ -n "${BR_SOURCE_DIR:-}" ]] && args+=(--source-dir="$BR_SOURCE_DIR")
if [[ -n "${BR_AI_MODEL:-}" ]]; then
  if [[ -n "${BR_AI_KEY:-}" ]]; then
    # Through the environment, because a command line is visible to other programs.
    export BHARATREADY_AI_KEY="$BR_AI_KEY"
    args+=(--ai-model="$BR_AI_MODEL")
  else
    echo "::notice::There is no AI key in this run, so the AI review is off."
    echo "GitHub does not give secrets to pull requests from forks. AI review is off."
  fi
fi
while IFS= read -r pattern; do
  [[ -n "$pattern" ]] && args+=(--allow-request="$pattern")
done <<<"$BR_ALLOW_REQUESTS"

if [[ -f "$baseline" ]]; then
  args+=(--baseline="$baseline")
elif [[ "$GITHUB_EVENT_NAME" == push ]]; then
  echo "::notice::First run. The problems found now become the starting point for later runs."
  fail_on=never
fi

code=0
"$RUNNER_TEMP/bharatready-venv/bin/bharatready" check "${args[@]}" --fail-on="$fail_on" \
  -- "$BR_URL" || code=$?

if [[ ! -f "$out/report.json" ]]; then
  echo "::error::BharatReady stopped before it could write a report. See the message above."
  exit 1
fi
mv "$out/index.html" "$out/bharatready-$BR_NAME.html"

case "$code" in
  0) result=passed ;;
  1) result=problems ;;
  *) result=incomplete ;;
esac
{
  echo "code=$code"
  echo "result=$result"
  echo "html=$out/bharatready-$BR_NAME.html"
  echo "json=$out/report.json"
} >>"$GITHUB_OUTPUT"
