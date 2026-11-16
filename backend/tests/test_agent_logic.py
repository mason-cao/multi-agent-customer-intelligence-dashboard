"""Regression tests for agent and data-generation logic."""

import hashlib
from types import SimpleNamespace

import pandas as pd
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.db.database import Base


@pytest.fixture
def engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'logic.db'}")
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


def _login(customer_id: str, timestamp: str, index: int) -> dict:
    return {
        "event_id": f"{customer_id}-{index}", "customer_id": customer_id,
        "timestamp": timestamp, "event_type": "login",
    }


def test_login_trend_counts_silent_weeks_as_zero(engine):
    """A customer who stops logging in is declining, not flat."""
    from app.services.feature_engine import compute_login_trend

    events = []
    # "faded": five logins a week for the first four weeks of the window, then nothing.
    for week in range(4):
        day = pd.Timestamp("2025-10-08") + pd.Timedelta(weeks=week, days=1)
        events += [_login("faded", day.strftime("%Y-%m-%dT10:00:00"), week * 10 + i) for i in range(5)]
    # "steady": one login every week of the window.
    for week in range(12):
        day = pd.Timestamp("2025-10-08") + pd.Timedelta(weeks=week, days=1)
        events.append(_login("steady", day.strftime("%Y-%m-%dT10:00:00"), week))

    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO behavior_events (event_id, customer_id, timestamp, event_type) "
            "VALUES (:event_id, :customer_id, :timestamp, :event_type)"
        ), events)
    with engine.connect() as conn:
        trend = compute_login_trend(conn).set_index("customer_id")["trend_direction"]

    assert trend["faded"] == "declining"
    assert trend["steady"] == "stable"


def test_topics_match_whole_word_starts_only():
    from app.agents.sentiment_agent import _extract_topics

    # "guide" contains "ui", which used to tag this ticket as a usability issue.
    guide = "How do we connect our Salesforce instance? The integration guide seems outdated."
    assert "usability" not in _extract_topics(guide)
    assert "integration" in _extract_topics(guide)
    # Stems still match their inflections.
    assert "onboarding" in _extract_topics("Our onboarding took weeks")
    assert "usability" in _extract_topics("The UI update made everything harder to find")


def test_missing_rating_is_scored_from_text_not_as_perfect():
    from app.agents.sentiment_agent import SentimentAgent

    feedback = pd.DataFrame([{
        "feedback_id": "f1", "customer_id": "c1", "submitted_at": "2025-01-01T00:00:00",
        "channel": "email", "rating": None, "text": "Frustrated with the constant bug reports.",
    }])
    scored = SentimentAgent()._score_feedback(feedback)

    assert scored.loc[0, "sentiment_score"] < 0
    assert scored.loc[0, "sentiment_label"] != "positive"


def test_churn_agent_reports_single_class_data_instead_of_crashing(engine):
    """With no churned customers there is nothing to train on; say so."""
    from app.agents.churn_agent import ChurnAgent

    with engine.begin() as conn:
        for i in range(30):
            conn.execute(text(
                "INSERT INTO customers (customer_id, name, email, company, industry, company_size, "
                "plan_tier, signup_date, region, acquisition_channel, is_churned) "
                "VALUES (:id, 'n', 'e', 'c', 'i', 's', 'p', '2025-01-01', 'r', 'a', 0)"
            ), {"id": f"c{i}"})
            conn.execute(text(
                "INSERT INTO customer_features (customer_id, engagement_score) VALUES (:id, 0.5)"
            ), {"id": f"c{i}"})

    with sessionmaker(bind=engine)() as db:
        result = ChurnAgent().execute(db)

    assert result["_status"] == "failed"
    assert "at least 2 churned" in result["error"]


def test_p1_insight_describes_the_p1_queue():
    """The insight used to quote the whole Critical tier as part of the P1 queue."""
    from app.agents.narrative.insights import _generate_insights

    stats = {
        "high_risk_pct": 35.0, "high_risk_count": 700,
        "high_value_at_risk_count": 0, "high_value_at_risk_revenue_fmt": "$0",
        "avg_sentiment": 0.0, "sentiment_label": "neutral",
        "negative_sentiment_pct": 0.0, "top_topics": [],
        "immediate_count": 331, "critical_count": 301,
        "escalation_count": 58, "payment_recovery_count": 273,
        "retention_count": 0, "total_customers": 2000,
        "segment_rev_share": {}, "segment_dist": {}, "segment_pct": {},
        "churn_by_segment": {}, "segment_avg_rev": {}, "growth_count": 0,
        "revenue_trend_pct": 0.0, "monthly_revenue_fmt": "$0", "prior_monthly_revenue": 0.0,
        "rec_action_dist": {},
    }
    p1 = next(i["text"] for i in _generate_insights(stats) if "P1 priority" in i["text"])

    assert "58 customer-success escalations and 273 payment recoveries" in p1
    assert "301" not in p1


def test_intent_keywords_do_not_match_inside_other_words():
    from app.agents.query.intents import classify_intent

    # "transaction" contains "action" and "stop" contains "top".
    assert classify_intent("transaction")[0] == "unsupported"
    assert classify_intent("stop")[0] == "unsupported"
    assert classify_intent("How is customer satisfaction?")[0] == "sentiment_by_segment"
    # Plurals still match their keyword.
    assert classify_intent("compare segments by revenue")[0] == "revenue_by_segment"


def test_same_seed_reproduces_the_dataset_including_ids(tmp_path):
    from app.services.data_generation.dataset import generate_dataset

    def fingerprint(name: str) -> str:
        engine = create_engine(f"sqlite:///{tmp_path / name}")
        generate_dataset(engine, customer_count=60, seed=11)
        with engine.connect() as conn:
            rows = [
                conn.execute(text(f"SELECT * FROM {table} ORDER BY 1")).fetchall()
                for table in ("customers", "orders", "behavior_events", "support_tickets", "feedback")
            ]
        engine.dispose()
        return hashlib.sha256(repr(rows).encode()).hexdigest()

    assert fingerprint("a.db") == fingerprint("b.db")


def test_generated_events_respect_event_type_contracts(engine):
    from app.services.data_generation.dataset import generate_dataset

    generate_dataset(engine, customer_count=80, seed=3)
    with engine.connect() as conn:
        count = lambda where: conn.execute(text(f"SELECT COUNT(*) FROM behavior_events WHERE {where}")).scalar_one()
        assert count("1 = 1") > 0
        assert count("event_type = 'feature_use' AND feature_name IS NULL") == 0
        assert count("event_type != 'feature_use' AND feature_name IS NOT NULL") == 0
        assert count("event_type = 'login' AND session_duration_sec IS NULL") == 0
        assert count("event_type != 'login' AND session_duration_sec IS NOT NULL") == 0
        assert count("timestamp > '2025-12-31T00:00:00'") == 0


def test_anthropic_adapter_reads_text_after_thinking_blocks():
    """Current models open replies with thinking blocks; content[0] is not text."""
    from app.services import llm_client

    adapter = llm_client._AnthropicAdapter("sk-ant-test", "claude-sonnet-5-5")
    reply = SimpleNamespace(
        content=[
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text='{"intent": "ticket_topics"}'),
        ],
        stop_reason="end_turn", model="claude-sonnet-5-5",
        usage=SimpleNamespace(input_tokens=3, output_tokens=4),
    )
    adapter._client = SimpleNamespace(messages=SimpleNamespace(create=lambda **_: reply))
    client = llm_client.LLMClient(mock=True)
    client._adapter = adapter

    assert client.route_query("what do tickets say?", ["ticket_topics"]) == {
        "intent": "ticket_topics", "params": {},
    }


def test_owner_passcode_verifies_with_the_stored_iteration_count():
    """Raising the iteration constant must not lock out an existing owner."""
    from app.services import owner_access

    legacy_hash = owner_access._hash_passcode("correct horse", iterations=1_000)

    assert owner_access._passcode_matches("correct horse", legacy_hash)
    assert not owner_access._passcode_matches("wrong horse", legacy_hash)
