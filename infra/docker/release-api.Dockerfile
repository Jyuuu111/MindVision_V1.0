FROM python:3.11-slim

WORKDIR /workspace
RUN sed -i 's|http://deb.debian.org/|https://deb.debian.org/|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends \
    libcairo2 \
    libpango-1.0-0 \
    libpangoft2-1.0-0 \
    libgdk-pixbuf-2.0-0 \
    libffi-dev \
    fontconfig \
    fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/workspace/apps/api-server:/workspace/services/orchestrator-service/app:/workspace/services/query-service/app:/workspace/services/collector-service/app:/workspace/services/risk-engine/app:/workspace/services/report-service/app:/workspace/services/media-service/app:/workspace/services/insight-service/app:/workspace/services/forum-service/app:/workspace/services/sentiment-service/app:/workspace
COPY apps/api-server/requirements.txt /workspace/apps/api-server/requirements.txt
COPY apps/api-server/requirements-ml.txt /workspace/apps/api-server/requirements-ml.txt
COPY infra/docker/requirements-release.lock.txt /workspace/apps/api-server/requirements-release.lock.txt
WORKDIR /workspace/apps/api-server
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --timeout 90 --retries 8 -r requirements.txt -c requirements-release.lock.txt \
    && pip check

ENV PYTHONDONTWRITEBYTECODE=1
RUN mkdir /workspace/config && ln -s /workspace/config/runtime.env /workspace/.env

COPY apps/api-server/app /workspace/apps/api-server/app
COPY services /workspace/services

CMD ["uvicorn", "app.v2_final:app", "--host", "0.0.0.0", "--port", "8000"]
