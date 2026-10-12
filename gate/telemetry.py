"""Traces: OpenTelemetry spans from the gate, sent to Arize Phoenix. DESIGN §9, SPEC §9.

(Plain-language background: Module7 notes 10-opentelemetry.md.)

    setup_tracing(app)   once at startup: tracer + exporter + automatic FastAPI spans
    StepSpans            one child span per gate step (step0_schema, step1_token, …)
    llm_span()           an OpenInference "LLM" span for each Claude call
    current_trace_id()   the id we return as X-Trace-Id and write into every audit row

We use plain OpenTelemetry + OTLP/HTTP (no vendor library), so changing tools later means
changing PHOENIX_COLLECTOR_ENDPOINT, not this code.

Privacy (DESIGN §9): every attribute passes through clean() before it is set. Keys named like
secrets are never set, and anything that looks like an email is masked. We also never put
request bodies, ad text or prompts into gate spans: an attribute we never set can't leak.
"""

from __future__ import annotations

import logging
import os
import re
from contextlib import contextmanager

from openinference.semconv.trace import OpenInferenceSpanKindValues, SpanAttributes
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
import opentelemetry.instrumentation.fastapi as _otel_fastapi
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Status, StatusCode
from starlette.routing import Match

log = logging.getLogger("gate.telemetry")
# Bug fix (found Day 6): opentelemetry-instrumentation-fastapi 0.63b1 reads `.path` on a route that
# only PARTIALLY matches (right path, wrong method), and FastAPI 0.141's included routers have no
# `.path`. Result: every 405 and every browser CORS preflight (OPTIONS) answered 500. The FULL-match
# branch already has this exact fallback; we give the partial branch the same one.
# Bug fix 2 (found Day 10, building the SLO report): that fallback is the RAW URL, and it fired for
# EVERY included router: span names like "POST /checkout/CM-1006" and "GET /actions/act_7h9j…" (one
# name per car / action), so the report couldn't find "POST /checkout/{stock_no}" at all. We look
# inside FastAPI's wrapper (original_router) for the route that matched and use ITS template.
def _route_template(routes, scope):
    partial = None
    for route in routes:
        match, _ = route.matches(scope)
        if match == Match.NONE:
            continue
        inner = getattr(route, "original_router", None)
        found = _route_template(inner.routes, scope) if inner is not None else getattr(route, "path", None)
        if match == Match.FULL:
            return found or scope.get("path")
        partial = partial or found
    return partial  # no route at all: None, like the library (a bot's random URL must not become a span name)


def _safe_route_details(scope):
    return _route_template(scope["app"].routes, scope)


_otel_fastapi._get_route_details = _safe_route_details

tracer = trace.get_tracer("pitcrew.gate")

SECRET_KEYS = re.compile(r"(key|token|secret|password|authorization|email|first_name|cookie)", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def clean(attrs: dict) -> dict:
    """Drop secret-looking keys, mask emails, keep only types OpenTelemetry accepts."""
    out = {}
    for k, v in attrs.items():
        if v is None or SECRET_KEYS.search(k):
            continue
        if isinstance(v, str):
            v = EMAIL.sub("<email>", v)[:300]
        elif not isinstance(v, (bool, int, float)):
            v = str(v)[:300]
        out[k] = v
    return out


def setup_tracing(app, project: str = "pitcrew") -> str:
    """Returns "phoenix" when traces are exported, "not_configured" otherwise (shown on /ready)."""
    endpoint = os.getenv("PHOENIX_COLLECTOR_ENDPOINT", "").rstrip("/")
    api_key = os.getenv("PHOENIX_API_KEY", "")
    # "openinference.project.name" tells Phoenix which project the spans belong to.
    provider = TracerProvider(resource=Resource.create({
        "service.name": "pitcrew-gate", "openinference.project.name": project}))
    status = "not_configured"
    if endpoint and api_key:
        if not endpoint.endswith("/v1/traces"):
            endpoint += "/v1/traces"
        exporter = OTLPSpanExporter(endpoint=endpoint, headers={"authorization": f"Bearer {api_key}"})
        provider.add_span_processor(BatchSpanProcessor(exporter))  # sends in the background, in batches
        status = "phoenix"
    else:
        log.warning("PHOENIX_* not set: spans are created but not exported")
    trace.set_tracer_provider(provider)
    # One server span per HTTP request; it also READS an incoming traceparent header, so a
    # crew run's spans and the gate's spans join one tree (Day 4).
    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider, excluded_urls="health",
                                       exclude_spans=["receive", "send"])  # per-chunk spans = noise
    # The gate's own outgoing calls (to the crew, to Vercel) carry traceparent: when the gate starts
    # a run, the crew's spans hang UNDER this request's span, so one run is one whole tree.
    HTTPXClientInstrumentor().instrument(tracer_provider=provider)
    return status


def current_trace_id() -> str:
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else os.urandom(16).hex()


class StepSpans:
    """One child span per pipeline step. begin() closes the previous step and opens the next,
    so the route's code stays flat (no deep 'with' nesting).

        steps = StepSpans()
        steps.begin("gate.step0_schema")
        steps.begin("gate.step1_token", agent=..., action=...)
        steps.close(outcome="pending_approval")
    """

    def __init__(self):
        self.span = None

    def begin(self, name: str, **attrs) -> None:
        self.close()
        self.span = tracer.start_span(name, attributes=clean(attrs))

    def annotate(self, **attrs) -> None:
        if self.span:
            self.span.set_attributes(clean(attrs))

    def refuse(self, code: str, message: str) -> None:
        """A guardrail said no: mark the step red in Phoenix, so 'where it stopped' is visible."""
        if self.span:
            self.span.set_attributes(clean({"gate.refused": code, "gate.message": message}))
            self.span.set_status(Status(StatusCode.ERROR, f"refused: {code}"))
        self.close()

    def close(self, **attrs) -> None:
        if self.span:
            self.span.set_attributes(clean(attrs))
            self.span.end()
            self.span = None


@contextmanager
def llm_span(agent: str, model: str):
    """An OpenInference LLM span: Phoenix shows it as a model call with tokens and cost."""
    with tracer.start_as_current_span(f"llm.call {model}") as span:
        span.set_attributes(clean({
            SpanAttributes.OPENINFERENCE_SPAN_KIND: OpenInferenceSpanKindValues.LLM.value,
            SpanAttributes.LLM_MODEL_NAME: model,
            SpanAttributes.LLM_PROVIDER: "anthropic",
            "pitcrew.agent": agent,
        }))
        yield span


def record_usage(span, tokens_in: int, tokens_out: int, cost: float) -> None:
    span.set_attributes({
        SpanAttributes.LLM_TOKEN_COUNT_PROMPT: tokens_in,
        SpanAttributes.LLM_TOKEN_COUNT_COMPLETION: tokens_out,
        SpanAttributes.LLM_TOKEN_COUNT_TOTAL: tokens_in + tokens_out,
        "pitcrew.cost_usd": round(cost, 8),
    })
