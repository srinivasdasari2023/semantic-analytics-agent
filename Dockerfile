FROM python:3.13-slim-trixie AS build
RUN pip install --no-cache-dir uv==0.11.32
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.13-slim-trixie
WORKDIR /app
RUN useradd --create-home --uid 10001 app
COPY --from=build /app/.venv ./.venv
ENV PATH=/app/.venv/bin:$PATH
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --start-period=15s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')"]
# Stops with an error unless SEMANTIC_AGENT_TOKEN is set.
CMD ["semantic-agent", "serve", "--host", "0.0.0.0"]
