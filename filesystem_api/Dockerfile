FROM ghcr.io/astral-sh/uv:0.9.26 AS uv
FROM python:3.12-slim
COPY --from=uv /uv /uvx /bin/
WORKDIR /app
COPY pyproject.toml ./
RUN uv sync --no-dev --no-install-project
COPY server.py ./
RUN mkdir -p /data && chown 10001:10001 /data
ENV PATH="/app/.venv/bin:$PATH"
USER 10001:10001
EXPOSE 8091
CMD ["python", "server.py"]
