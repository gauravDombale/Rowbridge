"""Logs and traces. Neither ever holds cell values, file names, keys or raw IP addresses."""

import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from time import perf_counter

import structlog
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from rowbridge.settings import Settings

log: structlog.stdlib.BoundLogger = structlog.get_logger()
tracer = trace.get_tracer("rowbridge")
PACKAGE = str(Path(__file__).parent)


def set_up_telemetry(settings: Settings, service: str) -> None:
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _errors_without_values,
            structlog.processors.JSONRenderer(),
        ],
        logger_factory=structlog.PrintLoggerFactory(sys.stdout),
    )
    logging.basicConfig(level=logging.WARNING, stream=sys.stdout)
    if settings.otel_exporter_otlp_endpoint:
        provider = TracerProvider(resource=Resource({"service.name": f"rowbridge-{service}"}))
        exporter = OTLPSpanExporter(f"{settings.otel_exporter_otlp_endpoint}/v1/traces")
        provider.add_span_processor(BatchSpanProcessor(exporter))
        trace.set_tracer_provider(provider)


def _errors_without_values(
    _logger: object, _method: str, event: structlog.typing.EventDict
) -> structlog.typing.EventDict:
    """Keeps an exception's type and place, not its message, which can quote a cell."""
    error = event.pop("exc_info", None)
    if isinstance(error, BaseException):
        event["error"] = type(error).__name__
        steps = []
        trace_back = error.__traceback__
        while trace_back is not None:
            code = trace_back.tb_frame.f_code
            if code.co_filename.startswith(PACKAGE):
                steps.append(f"{code.co_qualname}:{trace_back.tb_lineno}")
            trace_back = trace_back.tb_next
        event["where"] = steps
    return event


@contextmanager
def step(name: str, **attributes: str | int | float) -> Iterator[trace.Span]:
    """A trace span that also logs how long the step took."""
    started = perf_counter()
    with tracer.start_as_current_span(name, attributes=attributes, record_exception=False) as span:
        yield span
    log.info(name, seconds=round(perf_counter() - started, 3), **attributes)
