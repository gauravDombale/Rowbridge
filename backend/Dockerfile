# Used by the api, the worker and the one-shot migrate step. Build it from the repository root:
# docker build --file backend/Dockerfile .
FROM python:3.14.11-slim-trixie AS build
RUN pip install --no-cache-dir uv==0.14.0
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY backend ./
RUN uv sync --locked --no-dev

FROM python:3.14.11-slim-trixie
RUN useradd --system --uid 10001 rowbridge
COPY --from=build /app /app
# The demo files and the published results are part of the app
COPY samples /app/samples
COPY evals/results/latest.json /app/evals/results/latest.json
WORKDIR /app/backend
ENV PATH="/app/backend/.venv/bin:$PATH" PYTHONUNBUFFERED=1
USER rowbridge
# No access log, because it would hold visitors' addresses. The app writes its own
CMD ["uvicorn", "rowbridge.api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
