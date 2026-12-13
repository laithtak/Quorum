"""Smoke tests for consumers of run-scoped usage."""

import pytest
from typer.testing import CliRunner

from council import Orchestrator
from council.cli import app
from examples import basic_usage


@pytest.mark.parametrize("flag", ["--show", "--quiet"])
def test_ask(monkeypatch, make_counselor, flag):
    orch = Orchestrator([make_counselor()], rounds=1)
    monkeypatch.setattr("council.cli._build_orchestrator", lambda *args: orch)
    result = CliRunner().invoke(app, ["ask", "question", flag])
    assert result.exit_code == 0, result.exception
    assert "Mock." in result.output
    assert "60" in result.output


async def test_examples(monkeypatch, make_counselor, capsys):
    monkeypatch.setattr(
        basic_usage, "build_quick", lambda **kwargs: Orchestrator([make_counselor()])
    )
    monkeypatch.setattr(basic_usage, "create_provider", lambda config: make_counselor().provider)
    await basic_usage.example_quick()
    await basic_usage.example_mixed()
    await basic_usage.example_streaming()
    assert "FINAL: Mock." in capsys.readouterr().out


def test_api_usage(monkeypatch, make_counselor):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from web.api.main import app as api

    monkeypatch.setattr(
        "web.api.session.build_from_dict", lambda config: Orchestrator([make_counselor()], rounds=1)
    )
    with TestClient(api) as client:
        sid = client.post("/api/council/configure", json={"config": {}}).json()["session_id"]
        reply = client.post("/api/council/ask", json={"session_id": sid, "query": "q"}).json()
        assert reply["usage"][0]["total_tokens"] == 60
        with client.websocket_connect(f"/ws/{sid}") as ws:
            ws.send_json({"query": "q"})
            assert ws.receive_json()["type"] == "turn"
            assert ws.receive_json() == {
                "type": "final",
                "content": reply["final_response"],
                "usage": reply["usage"],
                "total_cost_usd": 0.002,
            }
