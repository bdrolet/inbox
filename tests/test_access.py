import base64
import json

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from api.access import require_agent, require_reader, require_sender

LISTS = {"read": "MESSAGES_READERS", "send": "MESSAGES_SENDERS", "agent": "MESSAGES_AGENTS"}


def _jwt(claims: dict) -> str:
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"hdr.{payload}.sig"


def _client() -> TestClient:
    app = FastAPI()

    @app.get("/read")
    def read(who: str = Depends(require_reader)) -> dict:
        return {"who": who}

    @app.get("/send")
    def send(who: str = Depends(require_sender)) -> dict:
        return {"who": who}

    @app.get("/agent")
    def agent(who: str = Depends(require_agent)) -> dict:
        return {"who": who}

    return TestClient(app)


def _bearer(email: str | None) -> dict:
    return {"Authorization": f"Bearer {_jwt({'email': email})}"} if email else {}


def _cloud_run(monkeypatch, readers: str | None) -> None:
    monkeypatch.setenv("K_SERVICE", "inbox-api")
    for name in LISTS.values():
        monkeypatch.delenv(name, raising=False)
    if readers is not None:
        monkeypatch.setenv("MESSAGES_READERS", readers)


@pytest.mark.parametrize(
    "readers,token_email,status",
    [
        ("dana@example.com", "dana@example.com", 200),
        (" Dana@Example.com , x@example.com", "dana@example.com", 200),
        ("dana@example.com", "DANA@example.com", 200),
        ("x@example.com", "dana@example.com", 403),
        ("", "dana@example.com", 403),
        (" , ", "dana@example.com", 403),
        (None, "dana@example.com", 403),
        ("dana@example.com", None, 403),
    ],
)
def test_reader_list_on_cloud_run(monkeypatch, readers, token_email, status):
    _cloud_run(monkeypatch, readers)
    resp = _client().get("/read", headers=_bearer(token_email))
    assert resp.status_code == status
    if status == 403:
        assert resp.json() == {"detail": "not allowed"}
    else:
        assert resp.json() == {"who": "dana@example.com"}


@pytest.mark.parametrize(
    "headers",
    [
        {"Authorization": "Bearer not-a-jwt"},
        {"Authorization": "Bearer a.!!!.c"},
        {"Authorization": "Basic abc"},
        {"Authorization": "dana@example.com"},
        {"Authorization": f"Bearer {_jwt({'sub': 'dana@example.com'})}"},
        {"Authorization": f"Bearer {_jwt({'email': ''})}"},
        {"Authorization": f"Bearer {_jwt({'email': 5})}"},
        {"Authorization": f"Bearer hdr.{base64.urlsafe_b64encode(b'[1]').decode()}.sig"},
    ],
)
def test_unusable_credentials_are_403_not_500(monkeypatch, headers):
    _cloud_run(monkeypatch, "dana@example.com")
    resp = _client().get("/read", headers=headers)
    assert resp.status_code == 403
    assert resp.json() == {"detail": "not allowed"}


def test_lists_are_independent(monkeypatch):
    _cloud_run(monkeypatch, "dana@example.com")
    client = _client()
    headers = _bearer("dana@example.com")
    assert client.get("/read", headers=headers).status_code == 200
    assert client.get("/send", headers=headers).status_code == 403
    assert client.get("/agent", headers=headers).status_code == 403


@pytest.mark.parametrize(
    "path,name", [("/send", "MESSAGES_SENDERS"), ("/agent", "MESSAGES_AGENTS")]
)
def test_each_dependency_reads_its_own_list(monkeypatch, path, name):
    _cloud_run(monkeypatch, None)
    monkeypatch.setenv(name, "dana@example.com")
    client = _client()
    assert client.get(path, headers=_bearer("dana@example.com")).status_code == 200
    assert client.get(path, headers=_bearer("eli@example.com")).status_code == 403
    assert client.get("/read", headers=_bearer("dana@example.com")).status_code == 403


def test_list_is_read_on_every_call(monkeypatch):
    _cloud_run(monkeypatch, "x@example.com")
    client = _client()
    assert client.get("/read", headers=_bearer("dana@example.com")).status_code == 403
    monkeypatch.setenv("MESSAGES_READERS", "dana@example.com")
    assert client.get("/read", headers=_bearer("dana@example.com")).status_code == 200


def test_off_cloud_run_everything_is_allowed(monkeypatch):
    monkeypatch.delenv("K_SERVICE", raising=False)
    for name in LISTS.values():
        monkeypatch.delenv(name, raising=False)
    client = _client()
    for path in LISTS:
        resp = client.get(f"/{path}")
        assert resp.status_code == 200
        assert resp.json() == {"who": "local"}


def test_denial_logs_list_name_and_route_not_address(monkeypatch, caplog):
    _cloud_run(monkeypatch, "x@example.com")
    with caplog.at_level("INFO", logger="api.access"):
        _client().get("/read", headers=_bearer("dana@example.com"))
    assert "MESSAGES_READERS" in caplog.text
    assert "/read" in caplog.text
    assert "dana@example.com" not in caplog.text


def _serverless(email: str | None) -> dict:
    return {"X-Serverless-Authorization": f"Bearer {_jwt({'email': email})}"}


def test_forged_authorization_with_unlisted_serverless_token_is_403(monkeypatch):
    _cloud_run(monkeypatch, "dana@example.com")
    headers = {**_bearer("dana@example.com"), **_serverless("eli@example.com")}
    assert _client().get("/read", headers=headers).status_code == 403


@pytest.mark.parametrize("authorization", [{}, _bearer("eli@example.com")])
def test_listed_serverless_token_is_200(monkeypatch, authorization):
    _cloud_run(monkeypatch, "dana@example.com")
    resp = _client().get("/read", headers={**authorization, **_serverless("dana@example.com")})
    assert resp.status_code == 200
    assert resp.json() == {"who": "dana@example.com"}


@pytest.mark.parametrize(
    "bad", ["Bearer not-a-jwt", "Basic abc", "", f"Bearer {_jwt({'sub': 'dana@example.com'})}"]
)
def test_bad_serverless_header_never_falls_back_to_authorization(monkeypatch, bad):
    _cloud_run(monkeypatch, "dana@example.com")
    headers = {**_bearer("dana@example.com"), "X-Serverless-Authorization": bad}
    assert _client().get("/read", headers=headers).status_code == 403


def test_denial_logs_route_template_not_path_parameter(monkeypatch, caplog):
    _cloud_run(monkeypatch, "x@example.com")
    app = FastAPI()

    @app.get("/people/{handle}")
    def person(handle: str, who: str = Depends(require_reader)) -> dict:
        return {"who": who}

    with caplog.at_level("INFO", logger="api.access"):
        resp = TestClient(app).get("/people/dana-okafor", headers=_bearer("dana@example.com"))
    assert resp.status_code == 403
    ours = " ".join(r.getMessage() for r in caplog.records if r.name == "api.access")
    assert "/people/{handle}" in ours
    assert "dana-okafor" not in ours
