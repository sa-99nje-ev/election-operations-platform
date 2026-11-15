import os
from typing import Any

from fastapi import FastAPI
from opentelemetry import propagate, trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

_provider: TracerProvider | None = None
_instrumented_engines: set[int] = set()


def inject_trace_context() -> dict[str, str]:
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    return carrier


def extract_trace_context(carrier: dict[str, str] | None) -> Any:
    return propagate.extract(carrier or {})


def configure_tracing(
    app: FastAPI | None = None,
    service_name: str = "election-operations-platform",
    engine: Any | None = None,
) -> None:
    """Configure tracing with OTLP export only when an endpoint is configured."""
    global _provider

    if os.getenv("OTEL_SDK_DISABLED", "false").lower() == "true":
        return

    if _provider is None:
        ratio = float(os.getenv("OTEL_TRACE_RATIO", "0.1"))
        if not 0.0 <= ratio <= 1.0:
            raise ValueError("OTEL_TRACE_RATIO must be between 0.0 and 1.0")

        _provider = TracerProvider(
            resource=Resource.create({"service.name": os.getenv("OTEL_SERVICE_NAME", service_name)}),
            sampler=ParentBased(TraceIdRatioBased(ratio)),
        )
        endpoint = os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
        if endpoint:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            _provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
        trace.set_tracer_provider(_provider)

    if app is not None and not getattr(app.state, "otel_instrumented", False):
        FastAPIInstrumentor.instrument_app(app)
        app.state.otel_instrumented = True

    if engine is not None and id(engine) not in _instrumented_engines:
        from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

        SQLAlchemyInstrumentor().instrument(engine=engine.sync_engine, enable_commenter=False)
        _instrumented_engines.add(id(engine))
