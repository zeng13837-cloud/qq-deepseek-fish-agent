FROM node:22-slim AS frontend-builder

ARG NPM_REGISTRY=
WORKDIR /src/frontend

COPY frontend/package*.json ./
RUN if [ -n "$NPM_REGISTRY" ]; then npm config set registry "$NPM_REGISTRY"; fi && \
    npm config set fetch-retries 5 && \
    (npm ci --include=optional --no-audit --no-fund || npm install --no-audit --no-fund)

COPY frontend/ ./
RUN npm run build -- --outDir /out/static --emptyOutDir

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Shanghai

WORKDIR /app

# 安装轻量 ffmpeg CLI 供 Phase 16 语音 ASR 按需预处理（闲置 0 常驻内存）
RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg && \
    rm -rf /var/lib/apt/lists/*

# 先安装依赖以复用 Docker 构建层缓存（使用 -e 保证 app 路径恒指向 /app/backend/app）
COPY backend/pyproject.toml /app/backend/pyproject.toml
RUN mkdir -p /app/backend/app && \
    pip install --upgrade pip && \
    pip install -e "/app/backend[dev]"

COPY backend /app/backend
RUN rm -rf /app/backend/static
COPY --from=frontend-builder /out/static /app/backend/static

WORKDIR /app/backend
EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
