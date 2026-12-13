"""Development API trust boundary tests with isolated cookie jars."""

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from web.api.main import app


@pytest.fixture
def client(make_counselor, monkeypatch):
    from council import Orchestrator

    monkeypatch.setattr(
        "web.api.session.build_from_dict", lambda cfg: Orchestrator([make_counselor()], rounds=1)
    )
    with TestClient(app) as browser:
        yield browser


def create(client):
    response = client.post("/api/council/configure", json={"config": {"pack": "debate"}})
    assert response.status_code == 200
    assert "httponly" in response.headers["set-cookie"].lower()
    assert "samesite=strict" in response.headers["set-cookie"].lower()
    return response.json()["session_id"]


def test_cookie_required_for_every_session_route(client):
    sid = create(client)
    other = TestClient(app)
    create(other)
    path = f"/api/council/config/{sid}"
    assert other.get(path).status_code == 404
    assert other.put(path, json={"config": {}}).status_code == 404
    assert other.post("/api/council/ask", json={"session_id": sid, "query": "q"}).status_code == 404
    with pytest.raises(WebSocketDisconnect), other.websocket_connect(f"/ws/{sid}"):
        pytest.fail("Different client admitted")
    assert client.get(path).json() == {"pack": "debate"}
    assert client.put(path, json={"config": {"settings": {"rounds": 1}}}).status_code == 200
    assert client.get(path).json() == {"settings": {"rounds": 1}}


@pytest.mark.parametrize(
    "invalid",
    [
        {"counselors": [{"provider": "openai", "base_url": "https://example.invalid"}]},
        {"counselors": [{"api_key": "secret-canary"}]},
        {"counselors": [{"extra": {"token": "secret-canary"}}]},
        {"middleware": [{"type": "cache"}]},
        {"settings": {"credential": "secret-canary"}},
        {"model": "https://example.invalid"},
        {"provider": "unapproved"},
    ],
)
def test_reject_before_client_construction(client, invalid, monkeypatch):
    sid = create(client)

    def reject(config):
        pytest.fail("Unsafe config reached provider construction")

    monkeypatch.setattr("web.api.session.build_from_dict", reject)
    path = f"/api/council/config/{sid}"
    for response in (
        client.post("/api/council/configure", json={"config": invalid}),
        client.put(path, json={"config": invalid}),
    ):
        assert response.status_code == 422
        assert "secret-canary" not in response.text
    assert client.get(path).json() == {"pack": "debate"}


def test_origin_on_both_transports(client):
    sid = create(client)
    headers = {"origin": "https://example.invalid"}
    denied = client.get(f"/api/council/config/{sid}", headers=headers)
    assert denied.status_code == 403
    assert "access-control-allow-origin" not in denied.headers
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect(f"/ws/{sid}", headers=headers),
    ):
        pytest.fail("Untrusted origin admitted")
    with client.websocket_connect(f"/ws/{sid}", headers={"origin": "http://localhost:3000"}) as ws:
        ws.send_json({"query": "q"})
        assert ws.receive_json()["type"] == "turn"
        assert ws.receive_json()["type"] == "final"


def test_validation_does_not_echo(client):
    response = client.post("/api/council/configure", json={"config": "secret-canary"})
    assert response.status_code == 422
    assert "secret-canary" not in response.text
