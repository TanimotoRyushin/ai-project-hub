FROM python:3.12-slim
WORKDIR /app
COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev
COPY hub ./hub
COPY scripts ./scripts
ENV PATH="/app/.venv/bin:$PATH"
RUN install -d -m 0700 /var/lib/hub-oauth
EXPOSE 8000
CMD ["uvicorn", "hub.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log", "--no-proxy-headers"]
