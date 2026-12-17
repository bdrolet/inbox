import logging
import os

from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

# OpenTelemetry 1.46 made the logs signal public: `opentelemetry._logs`,
# `opentelemetry.sdk._logs` and the HTTP `_log_exporter` became deprecated
# aliases of `opentelemetry.logs`, `opentelemetry.sdk.logs` and `log_exporter`,
# and `LoggingHandler` left the SDK for opentelemetry-instrumentation-logging.
# Import from the new homes first and fall back to the old ones, so the
# versions the requirements allow (>=1.24,<1.47) all work.
try:
    from opentelemetry.logs import set_logger_provider
except ImportError:  # < 1.46
    from opentelemetry._logs import set_logger_provider
try:
    from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
except ImportError:  # < 1.46
    from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
try:
    from opentelemetry.sdk.logs import LoggerProvider
    from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
except ImportError:  # < 1.46
    from opentelemetry.sdk._logs import LoggerProvider
    from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
# The SDK's handler always put code.file.path, code.function.name and
# code.line.number on a record; instrumentation-logging's does only when asked.
_handler_kwargs: dict[str, bool] = {}
try:
    from opentelemetry.instrumentation.logging.handler import LoggingHandler

    _handler_kwargs = {"log_code_attributes": True}
except ImportError:  # an instrumentation-logging release older than its handler module
    from opentelemetry.sdk._logs import (  # type: ignore[attr-defined,assignment,no-redef]
        LoggingHandler,
    )

logger = logging.getLogger(__name__)

_meter_provider: MeterProvider | None = None
_tracer_provider: TracerProvider | None = None
_metric_reader: PeriodicExportingMetricReader | None = None

# Metric instruments — no-ops until setup_telemetry() runs
emails_processed: metrics.Counter = metrics.NoOpMeter("noop").create_counter("noop")
emails_duplicates: metrics.Counter = metrics.NoOpMeter("noop").create_counter("noop")
pipeline_errors: metrics.Counter = metrics.NoOpMeter("noop").create_counter("noop")
claude_tokens: metrics.Counter = metrics.NoOpMeter("noop").create_counter("noop")
human_feedback: metrics.Counter = metrics.NoOpMeter("noop").create_counter("noop")
confidence_hist: metrics.Histogram = metrics.NoOpMeter("noop").create_histogram("noop")
stage_duration: metrics.Histogram = metrics.NoOpMeter("noop").create_histogram("noop")
neighbors_hist: metrics.Histogram = metrics.NoOpMeter("noop").create_histogram("noop")
sweep_actions: metrics.Counter = metrics.NoOpMeter("noop").create_counter("noop")
events_published: metrics.Counter = metrics.NoOpMeter("noop").create_counter("noop")
people_lookup: metrics.Counter = metrics.NoOpMeter("noop").create_counter("noop")
people_lookup_duration: metrics.Histogram = metrics.NoOpMeter("noop").create_histogram("noop")
emails_sent_published: metrics.Counter = metrics.NoOpMeter("noop").create_counter("noop")
emails_bounced_published: metrics.Counter = metrics.NoOpMeter("noop").create_counter("noop")
message_events_published: metrics.Counter = metrics.NoOpMeter("noop").create_counter("noop")
messages_ingested: metrics.Counter = metrics.NoOpMeter("noop").create_counter("noop")
messages_embedded: metrics.Counter = metrics.NoOpMeter("noop").create_counter("noop")
embed_lag: metrics.Histogram = metrics.NoOpMeter("noop").create_histogram("noop")
agent_heartbeats: metrics.Counter = metrics.NoOpMeter("noop").create_counter("noop")


def setup_telemetry(service_name: str) -> None:
    """
    Initialize OTel MeterProvider, TracerProvider, and LoggerProvider targeting
    Grafana Cloud OTLP. No-ops when GRAFANA_OTLP_ENDPOINT is unset (local dev).
    """
    global _meter_provider, _tracer_provider, _metric_reader
    global emails_processed, emails_duplicates, pipeline_errors, claude_tokens
    global human_feedback, confidence_hist, stage_duration, neighbors_hist
    global sweep_actions, events_published
    global people_lookup, people_lookup_duration, emails_sent_published
    global emails_bounced_published, message_events_published, messages_ingested
    global messages_embedded, embed_lag, agent_heartbeats

    endpoint = os.environ.get("GRAFANA_OTLP_ENDPOINT")
    if not endpoint:
        return

    token = os.environ.get("GRAFANA_OTLP_TOKEN", "")
    headers = {"Authorization": f"Basic {token}"}
    resource = Resource({"service.name": service_name})

    # --- Traces ---
    _tracer_provider = TracerProvider(resource=resource)
    _tracer_provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{endpoint}/v1/traces", headers=headers))
    )
    trace.set_tracer_provider(_tracer_provider)

    # --- Metrics ---
    _metric_reader = PeriodicExportingMetricReader(
        OTLPMetricExporter(endpoint=f"{endpoint}/v1/metrics", headers=headers),
        export_interval_millis=60_000,
    )
    _meter_provider = MeterProvider(resource=resource, metric_readers=[_metric_reader])
    metrics.set_meter_provider(_meter_provider)

    meter = _meter_provider.get_meter(service_name)
    emails_processed = meter.create_counter(
        "inbox.emails.processed", description="Emails successfully processed"
    )
    emails_duplicates = meter.create_counter(
        "inbox.emails.duplicates", description="Duplicate emails skipped"
    )
    pipeline_errors = meter.create_counter(
        "inbox.pipeline.errors", description="Pipeline errors by stage"
    )
    claude_tokens = meter.create_counter(
        "inbox.claude.tokens", description="Claude API tokens consumed"
    )
    human_feedback = meter.create_counter(
        "inbox.human.feedback", description="Human label feedback events"
    )
    confidence_hist = meter.create_histogram(
        "inbox.classification.confidence",
        unit="{score}",
        description="Classification confidence score",
    )
    stage_duration = meter.create_histogram(
        "inbox.stage.duration", unit="ms", description="Duration of each pipeline stage"
    )
    neighbors_hist = meter.create_histogram(
        "inbox.neighbors.count",
        unit="{count}",
        description="Labeled neighbors retrieved for classification",
    )
    sweep_actions = meter.create_counter(
        "inbox.sweep.actions",
        description=(
            "Sweep actions by outcome (moved/held/skipped/errored/retriaged_kept/"
            "retriaged_demoted/retriaged_archived/republished)"
        ),
    )
    events_published = meter.create_counter(
        "inbox.events.published",
        description="Domain events published to email-events, by event type and outcome",
    )
    people_lookup = meter.create_counter(
        "inbox.people.lookup", description="people-api sender-context lookups by outcome"
    )
    people_lookup_duration = meter.create_histogram(
        "inbox.people.lookup.duration", unit="ms", description="people-api lookup latency"
    )
    emails_sent_published = meter.create_counter(
        "inbox.emails.sent.published", description="email_sent events published"
    )
    emails_bounced_published = meter.create_counter(
        "inbox.emails.bounced.published", description="email_bounced events published"
    )
    message_events_published = meter.create_counter(
        "inbox.message_events.published",
        description="message_received and message_sent events by event, channel and outcome",
    )
    messages_ingested = meter.create_counter(
        "inbox.messages.ingested",
        description="Agent-posted messages by channel, direction and outcome (stored/updated/duplicate)",
    )
    messages_embedded = meter.create_counter(
        "inbox.messages.embedded", description="Stored messages embedded, by channel"
    )
    embed_lag = meter.create_histogram(
        "inbox.messages.embed_lag",
        unit="s",
        description="Seconds from a message row's creation to its embedding",
    )

    agent_heartbeats = meter.create_counter(
        "inbox.agent.heartbeats", description="Mac agent heartbeats by channel and state"
    )

    # --- Logs ---
    log_provider = LoggerProvider(resource=resource)
    log_provider.add_log_record_processor(
        BatchLogRecordProcessor(OTLPLogExporter(endpoint=f"{endpoint}/v1/logs", headers=headers))
    )
    set_logger_provider(log_provider)
    logging.getLogger().addHandler(LoggingHandler(logger_provider=log_provider, **_handler_kwargs))

    logger.debug("OTel telemetry configured for service=%s endpoint=%s", service_name, endpoint)


def get_tracer() -> trace.Tracer:
    return trace.get_tracer("inbox")


def flush() -> None:
    """Force-flush all providers. Call before and after every Cloud Function invocation."""
    if _tracer_provider is not None:
        _tracer_provider.force_flush(timeout_millis=5_000)
    if _metric_reader is not None:
        _metric_reader.force_flush(timeout_millis=5_000)
