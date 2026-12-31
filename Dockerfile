FROM python:3.13-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

COPY --from=ghcr.io/astral-sh/uv:0.9.2 /uv /uvx /bin/

WORKDIR /app

COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project

COPY manage.py ./
COPY config ./config
COPY accounts ./accounts
COPY practice ./practice
COPY templates ./templates
COPY static ./static
COPY entrypoint.sh worker ./

RUN uv sync --frozen --no-dev --no-install-project \
    && uv run python manage.py collectstatic --noinput \
    && chmod +x /app/entrypoint.sh /app/worker

FROM python:3.13-slim AS runtime

ARG RELEASE=dev
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_SETTINGS_MODULE=config.settings \
    PORT=8080 \
    RELEASE=${RELEASE} \
    CP_RELEASE=${RELEASE} \
    PATH="/app/.venv/bin:${PATH}"

LABEL cp-try=1

WORKDIR /app

COPY --from=builder /app /app

RUN useradd --uid 1000 --user-group --create-home --home-dir /home/app --shell /usr/sbin/nologin app \
    && mkdir -p /data /tmp \
    && chown -R app:app /data /tmp

USER 1000

EXPOSE 8080

ENTRYPOINT ["/app/entrypoint.sh"]
