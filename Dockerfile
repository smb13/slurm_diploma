FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.11.23 /uv /usr/local/bin/uv
WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng tesseract-ocr-rus \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-cache
COPY app/ ./app/
COPY deploy/mattermost/init.py ./deploy/mattermost/init.py
CMD ["/app/.venv/bin/python", "-m", "app"]
