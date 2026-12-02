FROM python:3.11-slim
WORKDIR /app
COPY backend/requirements-api.txt .
RUN pip install --no-cache-dir --default-timeout=120 --retries=10 -r requirements-api.txt
COPY backend backend
COPY src src
CMD ["uvicorn", "backend.app.main:app", "--host", "0.0.0.0", "--port", "8000"]
