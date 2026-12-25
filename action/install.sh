#!/usr/bin/env bash
# Installs BharatReady away from the user's own files. "browser" adds Chromium and fonts.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"

if [[ "$(uname -s)" != Linux ]]; then
  echo "::error::BharatReady needs a Linux runner, such as ubuntu-latest."
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive
export UV_PROJECT_ENVIRONMENT="$RUNNER_TEMP/bharatready-venv"
uv sync --quiet --project "$root" --locked --no-dev --package bharatready --extra ai

if [[ "${1:-}" == browser ]]; then
  sudo=""
  [[ "$(id -u)" == 0 ]] || sudo="sudo -E"
  $sudo apt-get update -qq
  $sudo apt-get install -y -qq --no-install-recommends \
    fonts-noto-core fonts-noto-ui-core libatomic1 >/dev/null
  "$UV_PROJECT_ENVIRONMENT/bin/playwright" install --with-deps --only-shell chromium >/dev/null
fi
