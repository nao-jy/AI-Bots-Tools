FROM ghcr.io/astral-sh/uv:0.9.26 AS uv
FROM python:3.12-slim
COPY --from=uv /uv /uvx /bin/
WORKDIR /app
COPY gdrive/pyproject.toml ./
RUN uv sync --no-dev --no-install-project
COPY gdrive/server.py ./
COPY common ./common
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
USER 65534:65534
EXPOSE 8004
CMD ["python", "server.py"]
