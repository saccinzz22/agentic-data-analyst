"""End-to-end graph checks using invented development examples and an offline transport."""

import json
from unittest.mock import Mock

import pytest

from analyst.database.connection import QueryFailure, Result
from analyst.llm.client import Client, ModelError
from api.gemini import GeminiAnalyst
from api.models import Analyse
from api.service import Service
from decision.review import issues
from decision.scope import scope

CITY = "How many distinct cities do the sellers in PA represent?"
SQL = "SELECT COUNT(DISTINCT seller_city) AS places FROM sellers WHERE seller_state='PA'"


def draft(sql):
    content = {
        "sql": sql,
        "purpose": "test",
        "assumptions": [],
        "expected_columns": ["places"],
        "additional_queries_required": False,
    }
    return {"choices": [{"message": {"content": json.dumps(content)}}]}


def value(sql=SQL, n=15257):
    return Result(("places",), [(n,)], 7.1, False, sql)


@pytest.fixture
def offline(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "offline-only")
    monkeypatch.setenv("BENCHMARK_MAX_USD", "0")
    db = Mock()
    db.available_tables.return_value = ["sellers", "order_items"]
    db.schema.return_value = "sellers(seller_id TEXT, seller_city TEXT, seller_state TEXT)"
    db.execute.return_value = value()
    net = Mock(return_value=draft(SQL))
    monkeypatch.setattr(Client, "_request", net)
    return db, net


def test_projection_reaches_http_payload_once(offline):
    db, net = offline
    r = Service(db).analyse(Analyse(question=CITY, mode="gemini"), "test")
    assert r.status == "checked" and r.results.rows == [[15257]]
    assert r.evidence[0].sources == [[0]] and len(r.sql) == 1
    assert r.sql_ms == 7.1 and r.queries == 1 and r.usage.calls == 1
    assert r.limitations and "scope_checked" in r.trace
    assert "15257" not in str(net.call_args)


@pytest.mark.parametrize(
    "bad",
    [
        SQL.split(" WHERE")[0],
        SQL.replace("'PA'", "'RJ'"),
        SQL.replace("DISTINCT ", ""),
        SQL.replace("seller_city", "seller_id"),
        SQL.replace("='PA'", "='PA' OR 1=1"),
    ],
)
def test_missing_scope_repaired_once_without_data_or_answers(offline, bad):
    db, net = offline
    net.side_effect = [draft(bad), draft(SQL)]
    db.execute.side_effect = [value(bad), value()]
    s = GeminiAnalyst(db, Client()).run(CITY)
    assert s["status"] == "checked" and "correct_sql" in s["trace"]
    assert s["queries"] == net.call_count == 2
    assert "15257" not in str(net.call_args) and CITY in net.call_args.args[1]


def test_correction_error_cannot_disguise_disagreement(offline):
    db, net = offline
    net.side_effect = [draft(SQL), ModelError("Provider request failed (429) private")]
    db.execute.return_value = value(SQL.replace("'PA'", "'RO'"))
    s = GeminiAnalyst(db, Client()).run(CITY)
    assert s["status"] == "unverified" and not s.get("answer")
    assert s["queries"] == 1 and net.call_count == 2 and "private" not in str(s)


def test_sql_error_uses_only_fixed_feedback(offline):
    db, net = offline
    db.execute.side_effect = [QueryFailure("42703", 2), value()]
    s = GeminiAnalyst(db, Client()).run(CITY)
    assert s["status"] == "checked" and s["queries"] == 2 and net.call_count == 2
    assert "42703" in net.call_args.args[1]


def test_retry_transport_preserves_prompt(offline):
    db, net = offline
    net.side_effect = [ModelError("Provider request failed (503)"), draft(SQL)]
    s = GeminiAnalyst(db, Client()).run(CITY)
    assert s["status"] == "checked" and "retry_transport" in s["trace"]
    assert net.call_args_list[0] == net.call_args_list[1]


def test_no_formula_no_invented_fallback(offline):
    db, net = offline
    net.side_effect = ModelError("Provider request failed (429)")
    s = GeminiAnalyst(db, Client()).run(CITY)
    assert s["status"] == "unverified" and s["queries"] == 0
    assert net.call_count == 1
    db.execute.assert_not_called()


@pytest.mark.parametrize(
    "question,sql,expected",
    [
        (
            "How many orders were purchased in May 2017?",
            "SELECT COUNT(*) FROM orders WHERE order_purchase_timestamp >= '2017-05-01'",
            "month_filter",
        ),
        (
            "What was the total payment value?",
            "SELECT SUM(p.payment_value) FROM order_payments p JOIN order_items i USING (order_id)",
            "aggregate_each_fact_before_join",
        ),
        (
            "What was the total revenue?",
            "SELECT SUM(i.price) FROM order_items i JOIN orders o ON o.order_id=i.product_id",
            "join_key",
        ),
        (
            "How many unique customers?",
            "SELECT COUNT(DISTINCT customer_id) FROM customers",
            "customer_identity",
        ),
        ("What was the maximum freight?", "SELECT SUM(freight_value) FROM order_items", "extremum"),
    ],
)
def test_semantic_rejections(question, sql, expected):
    model = Mock(additional_queries_required=False, expected_columns=["places"])
    assert expected in issues(scope(question), value(sql), model)
