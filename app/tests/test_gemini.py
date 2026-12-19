"""Exercise the hosted app mode without sending any provider traffic."""

import json
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from analyst.database.connection import Result
from analyst.llm.client import Client, ModelError
from api.main import app
from api.service import Service


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "unused-for-mocks")
    monkeypatch.setenv("BENCHMARK_MAX_USD", "0")
    transport = Mock()
    monkeypatch.setattr(Client, "_request", transport)
    db = Mock()
    db.available_tables.return_value = ["sellers", "order_items"]
    db.schema.return_value = "sellers(seller_id TEXT, seller_state TEXT)"
    db.execute.return_value = Result(
        ("amount",), [(19,)], 1.2, False, "SELECT COUNT(*) AS amount FROM sellers"
    )
    monkeypatch.setattr(app.state, "service", Service(db), raising=False)
    with TestClient(app) as http:
        yield http, transport, db


def ask(http, question="How many registered sellers?", mode="gemini"):
    return http.post("/analyse", json={"mode": mode, "question": question, "session_id": "test"})


def response(sql="SELECT COUNT(*) AS amount FROM sellers"):
    content = dict(
        sql=sql,
        expected_columns=["amount"],
        purpose="count",
        assumptions=[],
        additional_queries_required=False,
    )
    return {
        "choices": [{"message": {"content": json.dumps(content)}}],
        "usage": {"prompt_tokens": 8, "completion_tokens": 20},
    }


def test_config_does_not_disclose_key_or_infer(setup, monkeypatch):
    http, transport, _ = setup
    assert http.get("/providers").json() == {"gemini": "configured"}
    monkeypatch.setenv("BENCHMARK_MAX_USD", "1")
    assert http.get("/providers").json() == {"gemini": "invalid_config"}
    assert ask(http).status_code == 503
    monkeypatch.delenv("GEMINI_API_KEY")
    assert http.get("/providers").json() == {"gemini": "missing_key"}
    assert ask(http).status_code == 503
    transport.assert_not_called()


def test_hosted_draft_has_local_evidence(setup):
    http, transport, db = setup
    transport.return_value = response()
    body = ask(http).json()
    assert body["status"] == "verified" and body["model"] == "gemini-3.8-flash"
    assert body["usage"]["calls"] == 1 and body["usage"]["output_tokens"] == 20
    assert not body["checks"] and db.execute.call_count == 2
    assert "unused-for-mocks" not in str(body)
    system, question = transport.call_args.args
    assert "seller_id" in system and question == "How many registered sellers?"
    assert "unused-for-mocks" not in system and "19" not in question
    assert ask(http, "Show as a table").json()["usage"]["calls"] == 0
    assert transport.call_count == 1


def test_no_hosted_calls_for_refusal_or_prior_local_history(setup):
    http, transport, _ = setup
    assert ask(http, mode="verified").json()["status"] == "verified"
    for q in (
        "Drop table orders",
        "What about 2017?",
        "Sales forecast",
        "How is business?",
        "Revenue in euros",
    ):
        data = ask(http, q).json()
        assert data["status"] in {"refused", "clarify", "unverified", "unsupported"}
    transport.assert_not_called()
    transport.return_value = response()
    assert ask(http).json()["usage"]["calls"] == 1
    http.post("/session/reset", json={"session_id": "test"}).raise_for_status()
    for mode in ("verified", "gemini"):
        assert ask(http, "What about 2017?", mode).json()["status"] == "clarify"
    assert transport.call_count == 1


@pytest.mark.parametrize("error", ["rejected", "quota", "invalid", "mismatch"])
def test_only_recoverable_disagreement_is_retried(setup, error):
    http, transport, db = setup
    if error == "quota":
        transport.side_effect = ModelError("Provider request failed (429) hidden")
    elif error == "rejected":
        transport.return_value = response("DELETE FROM sellers")
    elif error == "mismatch":
        transport.return_value = response()
        db.execute.side_effect = [
            Result(("amount",), [(18,)], 1, False, "SELECT COUNT(*) AS amount FROM sellers"),
            db.execute.return_value,
            Result(("amount",), [(18,)], 1, False, "SELECT COUNT(*) AS amount FROM sellers"),
        ]
    else:
        transport.return_value = {"choices": []}
    result = ask(http).json()
    if error == "mismatch":
        assert result["status"] == "unverified" and result["results"] is None
        assert transport.call_count == 2 and db.execute.call_count == 3
        assert "value_mismatch" in result["checks"]
        assert not result["evidence"]
        return
    assert result["status"] == "verified" and result["results"]["rows"] == [[19]]
    assert result["checks"] and any("local evidence" in s for s in result["limitations"])
    assert "hidden" not in str(result) and "DELETE" not in str(result)
    assert transport.call_count == 1 and db.execute.call_count == 1
