FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir uv==0.11.32
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN uv sync --locked --no-dev && useradd --create-home app \
    && mkdir data && chown app data
USER app
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
