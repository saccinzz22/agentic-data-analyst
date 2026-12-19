"""Streamlit rendering and local HTTP boundary without database or model I/O."""

from pathlib import Path

import httpx
from streamlit.testing.v1 import AppTest

from api import reports

PAGE = Path(__file__).resolve().parents[2] / "frontend/app.py"


def test_dashboard_without_backend(monkeypatch):
    paths = []

    def request(method, url, **kwargs):
        assert url.startswith("http://127.0.0.1:") and kwargs["trust_env"] is False
        paths.append(url.rsplit("/", 1)[1])
        if paths[-1] == "evaluation":
            return httpx.Response(
                200, json=reports.load().model_dump(), request=httpx.Request(method, url)
            )
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx, "request", request)
    ui = AppTest.from_file(str(PAGE), default_timeout=30).run()
    assert not ui.exception and ui.error and paths == ["providers"]
    ui.segmented_control[0].set_value("Agent Evaluation").run()
    assert not ui.exception and not ui.error
    assert paths[-1] == "evaluation"
    assert ui.metric[0].value == "83.33%" and len(ui.get("plotly_chart")) == 1
    ui.segmented_control[0].set_value("Business Overview").run()
    assert not ui.exception and ui.error and paths[-1] == "overview"


def test_configured_gemini_requires_explicit_submission(monkeypatch):
    sent = []

    def request(method, url, **kwargs):
        req = httpx.Request(method, url)
        if url.endswith("/providers"):
            return httpx.Response(200, json={"gemini": "configured"}, request=req)
        assert url.endswith("/analyse")
        sent.append(kwargs["json"])
        return httpx.Response(
            200,
            request=req,
            json={
                "status": "verified",
                "answer": "19 registered sellers.",
                "usage": {"input_tokens": 8, "output_tokens": 12},
                "queries": 2,
                "retries": 0,
                "trace": ["gemini_sql", "executed", "validate_claims"],
                "sql_ms": 4,
                "latency_ms": 550,
                "request_id": "test",
                "model": "gemini-3.8-flash",
                "results": {"columns": ["sellers"], "rows": [[19]]},
                "chart": None,
                "assumptions": [],
                "checks": [],
                "evidence": [],
                "sql": [],
                "insights": [],
                "limitations": [],
                "source_tables": ["sellers"],
            },
        )

    monkeypatch.setattr(httpx, "request", request)
    ui = AppTest.from_file(str(PAGE), default_timeout=30).run()
    assert not ui.exception and ui.radio[0].value == "Gemini 3.8 Flash"
    assert not sent
    ui.chat_input[0].set_value("How many registered sellers?").run()
    assert not ui.exception and len(sent) == 1 and sent[0]["mode"] == "gemini"
    assert any("SQL matched" in c.value for c in ui.caption)
    ui.run()
    assert len(sent) == 1
