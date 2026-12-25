FROM ghcr.io/astral-sh/uv:0.11.26-python3.12-trixie-slim

ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH PLAYWRIGHT_BROWSERS_PATH=/opt/browsers PYTHONUNBUFFERED=1
WORKDIR /app

# Packages and the browser change rarely, so they come before the code.
COPY pyproject.toml uv.lock .python-version ./
COPY packages/core/pyproject.toml packages/core/README.md packages/core/
COPY apps/demo-shop/pyproject.toml apps/demo-shop/
COPY apps/web/pyproject.toml apps/web/
COPY evals/pyproject.toml evals/
RUN uv sync --locked --no-install-workspace

# The browser version comes from uv.lock. Without the Noto fonts, every Hindi or
# Tamil page would look broken. Playwright's bundled Node needs libatomic1. The tests use git.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        fonts-noto-core fonts-noto-ui-core libatomic1 git \
    && playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/*

# GitHub's machines have these. The tests of the Action need them here too.
RUN apt-get update && apt-get install -y --no-install-recommends curl jq \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home checker
COPY --chown=checker . .
RUN uv sync --locked && chown checker /app
USER checker
CMD ["bharatready", "--help"]
