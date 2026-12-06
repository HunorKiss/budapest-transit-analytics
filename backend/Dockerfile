FROM python:3.12-slim
WORKDIR /app
# libgomp1 is the OpenMP runtime that XGBoost needs on Debian slim.
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.lock .
# CPU-only PyTorch build (no CUDA libraries) from the official CPU wheel index.
RUN pip install --no-cache-dir --default-timeout=120 --retries 8 \
    --extra-index-url https://download.pytorch.org/whl/cpu -r requirements.lock
COPY app ./app
COPY scripts ./scripts
COPY start-web-with-collector.sh ./start-web-with-collector.sh
COPY alembic ./alembic
COPY alembic.ini ./alembic.ini
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
