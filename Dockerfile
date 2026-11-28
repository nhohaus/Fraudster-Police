# Single image: FastAPI backend serving the built React frontend.
FROM node:22-slim AS web
WORKDIR /web
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.8.17 /uv /bin/uv
# Run as an unprivileged user, never root.
RUN groupadd --system --gid 10001 app && useradd --system --uid 10001 --gid app --home /app app
WORKDIR /app
COPY backend/ backend/
RUN uv sync --project backend --no-dev --frozen || uv sync --project backend --no-dev
COPY --from=web /web/dist frontend/dist
RUN mkdir -p /app/data /app/cache && chown -R app:app /app
ENV CLICKHOUSE_URL=http://clickhouse:8123 \
    UV_NO_SYNC=1 \
    PORT=8000
USER app
EXPOSE 8000
# Cloud Run injects PORT (8080); locally it stays 8000.
CMD ["sh", "-c", "exec uv run --project backend --no-dev uvicorn fraudster.app:app --host 0.0.0.0 --port ${PORT}"]
