FROM python:3.13-slim AS checked
WORKDIR /check
COPY scripts/check_boundaries.py ./scripts/check_boundaries.py
COPY backend/pyproject.toml ./backend/pyproject.toml
COPY backend/app ./backend/app
COPY frontend/ ./frontend/
COPY skills.yaml skills.lock skills.snapshot ./
COPY skillhub ./skillhub
RUN python scripts/check_boundaries.py --no-dialog --action docker
RUN python -m skillhub.image

FROM node:22.22.2-bookworm-slim AS ui-deps
WORKDIR /ui
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN corepack enable pnpm && pnpm install --frozen-lockfile

FROM ui-deps AS ui
COPY --from=checked /check/frontend/ ./
COPY --from=checked /check/backend/app/resources/agent_id.json /backend/app/resources/
RUN pnpm run typecheck && ./node_modules/.bin/vite build \
    && test -s dist/index.html && test -s dist/index.js && test -s dist/index.css

FROM python:3.13-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AGNO_TELEMETRY=false

RUN apt-get update \
    && apt-get install -y --no-install-recommends nginx \
    && rm -rf /var/lib/apt/lists/* \
    && rm -f /etc/nginx/sites-enabled/default

WORKDIR /app

COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && pip check

COPY --from=checked /check/backend/pyproject.toml .
COPY --from=checked /check/selected/app ./app
COPY --from=ui /ui/dist/ /app/static/home/
COPY deploy/nginx.conf /etc/nginx/conf.d/default.conf
COPY deploy/entrypoint.sh .
RUN chmod +x entrypoint.sh && test -f /app/app/main.py && bash -n entrypoint.sh && nginx -t

EXPOSE 80

HEALTHCHECK --interval=10s --timeout=3s --start-period=30s --retries=3 \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1/api/health', timeout=2).close()"]

ENTRYPOINT ["./entrypoint.sh"]
