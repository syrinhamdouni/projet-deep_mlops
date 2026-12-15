FROM python:3.11-slim

# Python runtime: unbuffered logs, no .pyc files, no pip cache in the image.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Dependencies first so code changes reuse this layer (CPU-only torch for Grad-CAM, ONNX Runtime for inference).
COPY backend/requirements-api.txt .
RUN pip install --default-timeout=120 --retries=10 -r requirements-api.txt

COPY backend backend
COPY src src

# Model files are not baked into the image: mount the versioned model directory
# (model.onnx, model.onnx.data, model.json, best.pt) read-only at /app/models.
# The monitoring SQLite database lives in /app/backend/data (mount a volume there).
RUN mkdir -p /app/models /app/backend/data

EXPOSE 8000

# The model loads at import time (ONNX session + Grad-CAM checkpoint): allow a start period.
HEALTHCHECK --interval=30s --timeout=10s --start-period=300s --start-interval=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request, sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"]

CMD ["uvicorn", "backend.app.main:app", "--host", "0.0.0.0", "--port", "8000"]
