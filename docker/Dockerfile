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
COPY requirements.txt .
# doctr installe la version graphique d'OpenCV, qui demande des bibliothèques d'affichage absentes de
# l'image : on ne garde que la version « headless » (même module cv2).
RUN pip install -r requirements.txt \
 && pip uninstall -y opencv-python opencv-python-headless \
 && pip install --no-deps opencv-python-headless==5.1.0.95
COPY config/ config/
COPY prompts/ prompts/
COPY scripts/ scripts/
COPY tests/ tests/
COPY pytest.ini .
COPY src/ src/
