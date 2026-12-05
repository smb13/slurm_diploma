FROM python:3.13-alpine

COPY --from=ghcr.io/astral-sh/uv:0.11.23 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-cache
COPY app/ ./app/
CMD ["/app/.venv/bin/python", "-m", "app"]
