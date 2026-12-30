"""Tracing with OpenTelemetry: one trace for each bid, across processes.

Off unless OTEL_EXPORTER_OTLP_ENDPOINT is set. Then every span here is a no-op that costs next
to nothing. The other OTEL_* variables work as usual, for example OTEL_TRACES_SAMPLER.

A trace has to be handed over wherever the work changes hands:
- to another thread: `contextvars.copy_context()`
- through Kafka: in the `traceparent` header
- through the outbox: in a column, because the relay runs later and in another process
"""

import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager

from opentelemetry import trace
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.propagate import extract, inject
from opentelemetry.sdk.resources import SERVICE_NAME, Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Span, SpanKind

tracer = trace.get_tracer("auction")


def setup(service: str) -> None:
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    provider = TracerProvider(resource=Resource.create({SERVICE_NAME: f"auction-{service}"}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)  # sends what is left when the process ends
    # One span for each Redis command. Commands outside a bid, such as those that only listen,
    # would each start a trace of their own, so they are left out.
    RedisInstrumentor().instrument(tracer_provider=_OnlyInsideATrace(provider))


def current() -> dict[str, str]:
    """The trace that we are in, as headers. Empty if there is none."""
    headers: dict[str, str] = {}
    inject(headers)
    return headers


@contextmanager
def span(
    name: str,
    parent: Mapping[str, str] | None = None,
    kind: SpanKind = SpanKind.INTERNAL,
    **attributes: str | int,
) -> Iterator[Span]:
    """A step of the current trace, or of the one in `parent`."""
    context = extract(parent) if parent is not None else None
    with tracer.start_as_current_span(name, context, kind, attributes) as current_span:
        yield current_span


@contextmanager
def step(
    name: str, headers: Mapping[str, str], kind: SpanKind, **attributes: str | int
) -> Iterator[None]:
    """Go on with the trace in the headers of a message. Does nothing if there is none."""
    if "traceparent" not in headers:
        yield
        return
    with span(name, headers, kind, **attributes):
        yield


class _OnlyInsideATrace(trace.TracerProvider):
    def __init__(self, provider: trace.TracerProvider) -> None:
        self._provider = provider

    def get_tracer(self, *args, **kwargs) -> trace.Tracer:
        return _QuietTracer(self._provider.get_tracer(*args, **kwargs))


class _QuietTracer(trace.Tracer):
    def __init__(self, tracer: trace.Tracer) -> None:
        self._tracer = tracer

    def start_span(self, *args, **kwargs) -> Span:
        if not trace.get_current_span().get_span_context().is_valid:
            return trace.INVALID_SPAN
        return self._tracer.start_span(*args, **kwargs)

    @contextmanager
    def start_as_current_span(self, *args, **kwargs) -> Iterator[Span]:
        if not trace.get_current_span().get_span_context().is_valid:
            yield trace.INVALID_SPAN
            return
        with self._tracer.start_as_current_span(*args, **kwargs) as current_span:
            yield current_span
