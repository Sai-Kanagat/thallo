# Thallo: API (FastAPI) and web (Next.js) in one image. Builds for amd64 and arm64.
FROM node:22-bookworm-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN NEXT_TELEMETRY_DISABLED=1 npm run build && npm prune --omit=dev

FROM python:3.14-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app NEXT_TELEMETRY_DISABLED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
COPY --from=node:22-bookworm-slim /usr/local/bin/node /usr/local/bin/node
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml ./
COPY thallo/ thallo/
RUN pip install --no-cache-dir ".[db,api]" playwright==1.56.0 \
    && python -m playwright install --with-deps chromium-headless-shell \
    && pip uninstall -y playwright
COPY api/ api/
COPY scripts/ scripts/
COPY db/ db/
COPY brand_templates/ brand_templates/
COPY deploy/start.sh deploy/start.sh
COPY --from=web /web /app/web
RUN useradd --create-home --uid 10001 thallo && chown -R thallo /app/web
USER thallo
EXPOSE 3000
CMD ["/app/deploy/start.sh"]
