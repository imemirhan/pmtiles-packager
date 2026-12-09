FROM node:22-slim AS frontend
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM node:22-slim AS style
WORKDIR /app/pipeline/style
COPY pipeline/style/package.json pipeline/style/package-lock.json ./
RUN npm ci --omit=dev

FROM alpine/git AS assets
ARG ASSETS_COMMIT=028c18f713baecad011301ff7a69acc39bcc2ae7
RUN git init -q /basemaps-assets && cd /basemaps-assets \
    && git fetch -q --depth 1 https://github.com/protomaps/basemaps-assets "$ASSETS_COMMIT" \
    && git checkout -q FETCH_HEAD && rm -rf .git

FROM python:3.14-slim
ARG TARGETARCH
ARG PMTILES_VERSION=1.31.2
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates redis-server && rm -rf /var/lib/apt/lists/*
RUN curl -fsSL "https://github.com/protomaps/go-pmtiles/releases/download/v${PMTILES_VERSION}/go-pmtiles_${PMTILES_VERSION}_Linux_$([ "$TARGETARCH" = arm64 ] && echo arm64 || echo x86_64).tar.gz" \
    | tar -xz -C /usr/local/bin pmtiles
COPY --from=node:22-slim /usr/local/bin/node /usr/local/bin/node
WORKDIR /app
COPY pipeline/requirements.txt pipeline/requirements.txt
COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir -r pipeline/requirements.txt -r backend/requirements.txt
COPY --from=assets /basemaps-assets work/basemaps-assets
COPY pipeline pipeline
COPY --from=style /app/pipeline/style/node_modules pipeline/style/node_modules
COPY backend backend
COPY --from=frontend /app/frontend/dist frontend/dist
COPY start.sh start.sh
RUN mkdir -p /data/out && chmod -R a+rwX /data work
ENV PYTHONUNBUFFERED=1 OUT_DIR=/data/out
EXPOSE 8765
CMD ["./start.sh"]
