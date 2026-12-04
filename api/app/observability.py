"""Prometheus metrics and OpenTelemetry tracing (one trace per question, one span per step)."""

from __future__ import annotations

import logging
from types import SimpleNamespace

from opentelemetry import trace
from prometheus_client import Counter, Histogram

log = logging.getLogger(__name__)

metrics = SimpleNamespace(
    runs_total=Counter("askdb_runs_total", "Questions answered, by final status", ["status"]),
    repairs_total=Counter("askdb_repairs_total", "Self-correction attempts"),
    llm_tokens=Counter("askdb_llm_tokens_total", "LLM tokens (input + output)", ["model"]),
    step_duration=Histogram(
        "askdb_step_duration_seconds", "Duration of each agent step", ["step"],
        buckets=(0.005, 0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 20),
    ),
    http_requests=Counter("askdb_http_requests_total", "HTTP requests", ["path", "status"]),
    feedback_total=Counter("askdb_feedback_total", "User feedback", ["rating"]),
)

tracer = trace.get_tracer("askdb")


def setup_tracing(endpoint: str, service_name: str = "askdb-api") -> None:
    """Export spans over OTLP/HTTP when an endpoint is configured (e.g. Jaeger at :4318)."""
    if not endpoint:
        return
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint.rstrip("/") + "/v1/traces")))
    trace.set_tracer_provider(provider)
    log.info("tracing to %s", endpoint)
