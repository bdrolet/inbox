"""clients/otel.py must import and wire its logging handler with the installed OpenTelemetry.

OpenTelemetry 1.46 moved `LoggingHandler` out of the SDK; an import that no longer
resolves crashes every deployed unit at start-up, so these tests fail on it first.
"""

import logging
import os
import subprocess
import sys
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def test_logging_handler_builds_on_a_logger_provider() -> None:
    from clients import otel

    provider = otel.LoggerProvider()
    try:
        handler = otel.LoggingHandler(logger_provider=provider)
        assert isinstance(handler, logging.Handler)
        otel.BatchLogRecordProcessor(otel.OTLPLogExporter(endpoint="http://127.0.0.1:9/v1/logs"))
    finally:
        provider.shutdown()


# setup_telemetry sets process-wide providers and adds a root handler, so it runs in a
# child process. The exporters are replaced with local ones: nothing leaves the machine.
_SETUP_SCRIPT = textwrap.dedent(
    """
    import io
    import logging

    from opentelemetry.sdk.metrics.export import ConsoleMetricExporter
    from opentelemetry.sdk.trace.export import ConsoleSpanExporter

    from clients import otel

    exported = []


    class FakeLogExporter:
        def __init__(self, **kwargs):
            pass

        def export(self, batch):
            for item in batch:
                record = getattr(item, "log_record", item)
                exported.append((record.body, dict(record.attributes or {})))

        def force_flush(self, timeout_millis=30_000):
            return True

        def shutdown(self):
            pass


    otel.OTLPLogExporter = FakeLogExporter
    otel.OTLPMetricExporter = lambda **kwargs: ConsoleMetricExporter(out=io.StringIO())
    otel.OTLPSpanExporter = lambda **kwargs: ConsoleSpanExporter(out=io.StringIO())

    otel.setup_telemetry("test")
    handlers = [h for h in logging.getLogger().handlers if isinstance(h, otel.LoggingHandler)]
    assert len(handlers) == 1, logging.getLogger().handlers
    logging.getLogger("otel-test").warning("one log line")
    otel.flush()
    handlers[0]._logger_provider.force_flush()
    assert [body for body, _ in exported] == ["one log line"], exported
    # The code location the SDK's handler always added stays on every record.
    attributes = exported[0][1]
    assert attributes.get("code.function.name") == "<module>", attributes
    assert attributes.get("code.file.path") == "<string>", attributes
    assert isinstance(attributes.get("code.line.number"), int), attributes
    print("ok")
    """
)


def test_setup_telemetry_wires_the_logging_handler() -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GRAFANA_", "OTEL_"))}
    env["GRAFANA_OTLP_ENDPOINT"] = "http://127.0.0.1:9"
    env["GRAFANA_OTLP_TOKEN"] = "dummy"
    result = subprocess.run(
        [sys.executable, "-c", _SETUP_SCRIPT],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"
