FROM node:22-bookworm-slim AS frontend
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN --mount=type=secret,id=build_ca \
    if [ -r /run/secrets/build_ca ]; then export NODE_EXTRA_CA_CERTS=/run/secrets/build_ca; fi \
    && npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 UV_LINK_MODE=copy PATH="/app/backend/.venv/bin:$PATH"
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv
RUN apt-get update && apt-get install -y --no-install-recommends \
    poppler-utils tesseract-ocr tesseract-ocr-rus tesseract-ocr-eng libgomp1 fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN --mount=type=secret,id=build_ca \
    if [ -r /run/secrets/build_ca ]; then export SSL_CERT_FILE=/run/secrets/build_ca; fi \
    && uv sync --locked --no-dev
COPY backend/konturai/ ./konturai/
COPY --from=frontend /src/frontend/dist /app/frontend/dist
RUN groupadd --system konturai && useradd --system --gid konturai konturai \
    && chmod -R a+rX /app/backend/konturai /app/frontend/dist \
    && install -d -m 700 -o konturai -g konturai /app/data
USER konturai
EXPOSE 8765
CMD ["python", "-m", "uvicorn", "konturai.main:app", "--host", "0.0.0.0", "--port", "8765", "--no-proxy-headers"]
