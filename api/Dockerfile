# DEPRECATED LEGACY PATH: Use the root Dockerfile (`./Dockerfile`) referenced by docker-compose.yml.
# Kept aligned on port 8080 with agent/ included so accidental builds do not drift.
FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY api ./api
COPY agent ./agent
COPY seeds ./seeds
COPY scripts ./scripts

ENV PYTHONUNBUFFERED=1
ENV API_PORT=8080

RUN useradd --create-home --uid 10001 appuser && \
    mkdir -p /data /app/logs /app/reports && \
    chown -R appuser:appuser /app /data

USER appuser
EXPOSE 8080

CMD ["sh", "-c", "uvicorn api.main:app --host 0.0.0.0 --port ${API_PORT:-8080}"]
