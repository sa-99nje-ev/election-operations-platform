from fastapi import FastAPI
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.core.tracing import (
    configure_tracing,
    extract_trace_context,
    inject_trace_context,
)


def test_configure_tracing_registers_fastapi_instrumentation(monkeypatch):
    monkeypatch.delenv("OTEL_SDK_DISABLED", raising=False)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "http://localhost:4318/v1/traces")
    app = FastAPI()

    configure_tracing(app)

    assert getattr(app.state, "otel_instrumented", False) is True


def test_trace_context_correlates_dispatch_child_span():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("test")

    with tracer.start_as_current_span("vote.request") as request_span:
        carrier = inject_trace_context()
    with tracer.start_as_current_span(
        "outbox.dispatch",
        context=extract_trace_context(carrier),
    ):
        pass

    spans = exporter.get_finished_spans()
    request_span, dispatch_span = spans
    assert dispatch_span.context.trace_id == request_span.context.trace_id
    assert dispatch_span.parent.span_id == request_span.context.span_id
    assert "voter_id" not in dispatch_span.attributes
    assert "candidate_id" not in dispatch_span.attributes
