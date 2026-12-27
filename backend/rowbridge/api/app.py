"""Builds the FastAPI application."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

from rowbridge.api import health, imports, results
from rowbridge.api.context import AppContext
from rowbridge.api.errors import add_error_handlers
from rowbridge.api.middleware import FORM_OVERHEAD_BYTES, BodyLimit, RequestLog
from rowbridge.api.models import SampleRequest
from rowbridge.db.engine import make_engine, make_sessions
from rowbridge.jobs import make_jobs
from rowbridge.settings import Settings, get_settings
from rowbridge.telemetry import set_up_telemetry

API_PREFIX = "/api/v1"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    set_up_telemetry(settings, "api")
    engine = make_engine(settings)
    jobs = make_jobs(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with jobs.open_async():
            yield
        await engine.dispose()

    app = FastAPI(
        title="Rowbridge",
        version="0.1.0",
        lifespan=lifespan,
        openapi_url=f"{API_PREFIX}/openapi.json",
        docs_url=f"{API_PREFIX}/docs",
        redoc_url=None,
    )
    app.state.engine = engine
    app.state.context = AppContext(settings, make_sessions(engine), jobs)
    add_error_handlers(app)
    for router in (health.router, imports.router, results.router):
        app.include_router(router, prefix=API_PREFIX)
    app.add_middleware(BodyLimit, max_bytes=settings.file_limits.max_bytes + FORM_OVERHEAD_BYTES)
    app.add_middleware(RequestLog)
    if settings.otel_exporter_otlp_endpoint:
        FastAPIInstrumentor.instrument_app(app)
    _describe_uploads(app)
    return app


def _describe_uploads(app: FastAPI) -> None:
    """Adds the sample request's shape, which the upload route reads by hand."""

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            schema = get_openapi(title=app.title, version=app.version, routes=app.routes)
            sample = SampleRequest.model_json_schema(ref_template="#/components/schemas/{model}")
            definitions = sample.pop("$defs", {})
            schema["components"]["schemas"] |= {**definitions, "SampleRequest": sample}
            app.openapi_schema = schema
        return app.openapi_schema

    app.openapi = openapi  # type: ignore[method-assign]
