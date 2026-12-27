FROM docker:29-cli AS docker

FROM python:3.14.11-slim-trixie AS build
RUN pip install --no-cache-dir uv==0.14.0
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev

FROM python:3.14.11-slim-trixie
RUN useradd --system --uid 10001 runner
COPY --from=docker /usr/local/bin/docker /usr/local/bin/docker
COPY --from=build /app /app
COPY main.py /app/
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
USER runner
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8100", "--no-access-log"]
