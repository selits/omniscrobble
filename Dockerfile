FROM python:3.15-slim

ARG OMNISCROBBLE_GIT_SHA=

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TRAKT_TOKENS_FILE=/app/data/trakt_tokens.json \
    OMNISCROBBLE_GIT_SHA=${OMNISCROBBLE_GIT_SHA}

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 10001 appuser \
    && useradd -u 10001 -g appuser -s /bin/sh -d /app appuser

COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt

COPY --chown=appuser:appuser . .

# Ensure data directory exists and is owned by appuser
RUN mkdir -p /app/data && chown appuser:appuser /app/data

USER appuser

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD curl -f http://localhost:8080/health || exit 1

CMD ["python", "main.py"]
