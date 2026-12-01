# syntax=docker/dockerfile:1
# ---- 构建阶段：uv 安装依赖到独立虚拟环境 ----
FROM python:3.11-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy

# 先装依赖（利用层缓存），再拷源码
COPY pyproject.toml uv.lock ./
COPY packages ./packages
# 公共服务使用仓库内锁定分发包，不依赖宿主机目录。
COPY vendor ./vendor
RUN uv sync --frozen --no-install-project --no-dev

COPY app ./app

# ---- 运行阶段：slim 运行时，仅带 venv 与源码 ----
FROM python:3.11-slim

WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1

COPY --from=builder /app/.venv /app/.venv
# agent-core 使用仓库内 editable 包。
COPY packages ./packages
COPY app ./app
# 模型目录模板在启动时读取，必须随运行镜像提供。
COPY configs ./configs
# 合成品类资料只在显式 CATEGORY_KNOWLEDGE_MODE=fixture 时加载。
COPY knowledge ./knowledge
# 版本化商品底座由已安装的 commerce-service 包提供，不依赖宿主机 data 目录。

# 运行时数据目录（会话/偏好；向量库走 QDRANT_URL 指向 qdrant 服务）
RUN mkdir -p /app/data
ENV DATA_DIR=/app/data

EXPOSE 8000
CMD ["uvicorn", "app.presentation.server:app", "--host", "0.0.0.0", "--port", "8000"]
