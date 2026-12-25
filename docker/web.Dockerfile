# The hosted version. Smaller than the development image: no tests, benchmark or dev tools.
FROM ghcr.io/astral-sh/uv:0.11.26-python3.12-trixie-slim

ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH PLAYWRIGHT_BROWSERS_PATH=/opt/browsers PYTHONUNBUFFERED=1
WORKDIR /app

COPY pyproject.toml uv.lock .python-version ./
COPY packages/core/pyproject.toml packages/core/README.md packages/core/
COPY apps/demo-shop/pyproject.toml apps/demo-shop/
COPY apps/web/pyproject.toml apps/web/
COPY evals/pyproject.toml evals/
RUN uv sync --locked --no-dev --package bharatready-web --no-install-workspace

# Without the Noto fonts, every Hindi or Tamil page would look broken.
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-noto-core fonts-noto-ui-core libatomic1 \
    && playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/*

COPY packages/core packages/core
COPY apps/web apps/web
RUN uv sync --locked --no-dev --no-editable --package bharatready-web \
    && useradd --create-home checker
USER checker
WORKDIR /home/checker
EXPOSE 8000
CMD ["bharatready-web", "serve", "--host", "0.0.0.0"]
