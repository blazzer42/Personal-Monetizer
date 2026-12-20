# Control panel image. Deploy on Render, Fly.io, Railway, a VPS...
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends fonts-inter git && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml ./
COPY pm ./pm
COPY web ./web
COPY config ./config
RUN pip install --no-cache-dir -e .
ENV PORT=8000
CMD ["sh", "-c", "uvicorn web.app:app --host 0.0.0.0 --port ${PORT}"]
