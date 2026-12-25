# Trois images : services (serveur MCP et interface), mlflow, api (avec PyTorch CPU).
FROM python:3.11-slim AS base
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

FROM base AS services
COPY docker/requirements-services.txt .
RUN pip install -r requirements-services.txt
COPY config/ config/
COPY src/ src/

FROM base AS mlflow
RUN pip install mlflow==3.19.0

FROM base AS api
# libgl1 et libglib2.0-0 : nécessaires à OpenCV (RapidOCR)
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY config/ config/
COPY prompts/ prompts/
COPY scripts/ scripts/
COPY tests/ tests/
COPY pytest.ini .
COPY src/ src/
