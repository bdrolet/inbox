import base64
import json
import sys
import types

import pytest

_fake_db = types.ModuleType("clients.db")
_fake_db.get_conn = lambda: None
sys.modules.setdefault("clients.db", _fake_db)

import main  # noqa: E402


class CE:
    def __init__(self, data, attrs):
        self.data = {
            "message": {
                "data": base64.b64encode(json.dumps(data).encode()).decode(),
                "attributes": attrs,
            }
        }


@pytest.fixture
def routes(monkeypatch):
    import handlers.embed

    log = []
    monkeypatch.setattr(handlers.embed, "run", lambda p, m: log.append(("embed", p, m)))
    monkeypatch.setattr(main, "_run_pipeline", lambda n, m, context=None: log.append("pipeline"))
    monkeypatch.setattr(main, "_run_sent", lambda n, context=None: log.append("sent"))
    monkeypatch.setattr(main, "_get_model", lambda: "model")
    return log


def test_process_routes_embed_jobs(routes):
    main.process(CE({"message_ids": ["a"]}, {"job": "embed"}))
    assert routes == [("embed", {"message_ids": ["a"]}, "model")]


def test_process_without_job_attribute_is_unchanged(routes):
    main.process(CE({"resourceData": {"id": "x"}}, {}))
    main.process(CE({"resourceData": {"id": "x"}}, {"folder": "sentitems"}))
    assert routes == ["pipeline", "sent"]
