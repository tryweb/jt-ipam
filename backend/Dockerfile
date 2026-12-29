# jt-ipam backend — Docker image
#
# Multi-stage build:
#   1. builder — build wheel
#   2. runtime — slim Python with only runtime deps

# ── Builder ──
FROM python:3.12-slim AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc libffi-dev libssl-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY backend/pyproject.toml backend/README.md ./
COPY backend/app/ app/
COPY backend/alembic/ alembic/
COPY backend/alembic.ini .

RUN pip install --no-cache-dir build && \
    python -m build --wheel

# ── Runtime ──
FROM python:3.12-slim

LABEL org.opencontainers.image.title="jt-ipam-backend" \
      org.opencontainers.image.source="https://github.com/tryweb/jt-ipam" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later"

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl ca-certificates postgresql-client \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY --from=builder /build/dist/*.whl /tmp/
RUN pip install --no-cache-dir /tmp/*.whl 'uvicorn[standard]'

COPY --from=builder /build/alembic/ alembic/
COPY --from=builder /build/alembic.ini .

# agent 安裝腳本（供 /api/v1/scan-agents/installer.sh 等端點使用）
COPY agent/ /app/agent/

COPY scripts/ /app/scripts/

COPY backend/scripts/docker-entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

# 以非特權帳號執行（與 systemd 安裝及 deploy/docker 一致）；程式碼維持 root 所有、唯讀，
# 只有執行期資料目錄（上傳、稽核錨定、GeoIP、匯入暫存）由 jtipam 擁有。
ENV PYTHONDONTWRITEBYTECODE=1 \
    HOME=/var/lib/jt-ipam
RUN useradd --system --uid 10001 --user-group --home-dir /var/lib/jt-ipam --shell /usr/sbin/nologin jtipam \
    && install -d -o jtipam -g jtipam -m 0750 /var/lib/jt-ipam /var/lib/jt-ipam/uploads

USER jtipam

EXPOSE 8000

ENTRYPOINT ["/entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "4", "--proxy-headers", "--forwarded-allow-ips", "*", "--no-server-header"]
