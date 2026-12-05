"""Churn scoring trains on point-in-time features and covers active customers only.

Features used to be measured at the end of the data window for everyone, so a
customer who had already left showed no recent activity and the model simply
recognised past churn. These tests pin the fix in place.
"""

import json
from datetime import datetime

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.db.database import Base


@pytest.fixture(scope="module")
def pipeline(tmp_path_factory):
    """One generated workspace with every agent run, shared by this module."""
    from app.services.data_generation.dataset import generate_dataset
    from app.services.pipeline import execute_pipeline

    engine = create_engine(f"sqlite:///{tmp_path_factory.mktemp('churn') / 'ws.db'}")
    Base.metadata.create_all(engine)
    generate_dataset(engine, customer_count=400, churn_rate=0.2, seed=7)
    outcomes = {
        outcome.spec.label: outcome.output
        for outcome in execute_pipeline(sessionmaker(bind=engine))
    }
    yield engine, outcomes
    engine.dispose()


@pytest.fixture
def engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'features.db'}")
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


def _scalar(engine, sql: str):
    with engine.connect() as connection:
        return connection.execute(text(sql)).scalar_one()


def _active_count(engine) -> int:
    return _scalar(engine, "SELECT COUNT(*) FROM customers WHERE is_churned = 0")


def _logins(engine, rows: list[tuple[str, str]]):
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO behavior_events (event_id, customer_id, timestamp, event_type) "
                "VALUES (:event_id, :customer_id, :timestamp, 'login')"
            ),
            [
                {"event_id": f"e{i}", "customer_id": customer_id, "timestamp": timestamp}
                for i, (customer_id, timestamp) in enumerate(rows)
            ],
        )


def test_churned_customers_do_not_all_have_auto_renew_disabled():
    """auto_renew = 0 for every churned customer let the model read the label."""
    from app.services.data_generation.customers import generate_subscriptions

    customers = pd.DataFrame({
        "customer_id": [f"c{i}" for i in range(400)],
        "plan_tier": "starter",
        "signup_date": "2025-01-01",
        "is_churned": [1] * 200 + [0] * 200,
    })
    subscriptions = generate_subscriptions(customers, np.random.default_rng(0)).merge(
        customers[["customer_id", "is_churned"]], on="customer_id",
    )
    renewal_rate = subscriptions.groupby("is_churned")["auto_renew"].mean()

    assert 0 < renewal_rate[1] < renewal_rate[0]


def test_point_in_time_features_ignore_activity_after_each_customers_cutoff(engine):
    from app.services.feature_engine import compute_event_features

    _logins(engine, [
        ("early", "2025-06-10T10:00:00"), ("early", "2025-06-25T10:00:00"),
        ("late", "2025-06-10T10:00:00"), ("late", "2025-06-25T10:00:00"),
    ])
    as_of = pd.DataFrame({
        "customer_id": ["early", "late"],
        "as_of": [datetime(2025, 6, 20), datetime(2025, 6, 30)],
    })
    with engine.connect() as connection:
        features = compute_event_features(connection, as_of).set_index("customer_id")

    assert features.loc["early", "total_event_count"] == 1
    assert features.loc["early", "login_frequency_30d"] == 1
    assert features.loc["late", "total_event_count"] == 2


def test_point_in_time_sentiment_ignores_feedback_after_the_cutoff(engine):
    from app.services.feature_engine import compute_sentiment_features

    with engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO feedback (feedback_id, customer_id, submitted_at, channel, rating, text) VALUES "
            "('f1', 'c1', '2025-03-01T09:00:00', 'nps_survey', 9, 'great'), "
            "('f2', 'c1', '2025-05-01T09:00:00', 'nps_survey', 2, 'awful')"
        ))
        connection.execute(text(
            "INSERT INTO sentiment_results (document_id, document_type, customer_id, "
            "sentiment_score, sentiment_label) VALUES "
            "('f1', 'feedback', 'c1', 0.8, 'positive'), "
            "('f2', 'feedback', 'c1', -0.7, 'negative')"
        ))
    as_of = pd.DataFrame({"customer_id": ["c1"], "as_of": [datetime(2025, 4, 1)]})
    with engine.connect() as connection:
        features = compute_sentiment_features(connection, as_of).set_index("customer_id")

    assert features.loc["c1", "avg_sentiment"] == pytest.approx(0.8)
    assert features.loc["c1", "nps_score"] == 9


def test_support_features_handle_customers_with_no_resolved_tickets(engine):
    """An early cutoff can see only open tickets; resolution time is then NULL."""
    from app.services.feature_engine import compute_support_features

    with engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO support_tickets (ticket_id, customer_id, created_at, category, "
            "priority, subject, text, resolution_status) VALUES "
            "('t1', 'c1', '2025-12-20T10:00:00', 'technical', 'high', 's', 'x', 'open')"
        ))
    with engine.connect() as connection:
        support = compute_support_features(connection).set_index("customer_id")

    assert support.loc["c1", "support_ticket_count_30d"] == 1
    assert pd.isna(support.loc["c1", "avg_resolution_hours"])


def test_single_reference_date_matches_the_same_date_given_per_customer(engine):
    """BehaviorAgent's one-date call and the churn model's per-customer call
    must be the same computation, or training and scoring drift apart."""
    from app.services.feature_engine import REFERENCE_DATE, compute_event_features

    _logins(engine, [
        ("a", "2025-12-20T10:00:00"), ("a", "2025-11-02T10:00:00"), ("b", "2025-12-29T10:00:00"),
    ])
    with engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO customers (customer_id, name, email, company, industry, company_size, "
            "plan_tier, signup_date, region, acquisition_channel) VALUES "
            "('a', 'n', 'e', 'c', 'i', 's', 'p', '2025-01-01', 'r', 'x'), "
            "('b', 'n', 'e', 'c', 'i', 's', 'p', '2025-01-01', 'r', 'x')"
        ))
    as_of = pd.DataFrame({"customer_id": ["a", "b"], "as_of": [REFERENCE_DATE] * 2})
    with engine.connect() as connection:
        single = compute_event_features(connection).sort_values("customer_id")
        per_customer = compute_event_features(connection, as_of).sort_values("customer_id")

    pd.testing.assert_frame_equal(single.reset_index(drop=True), per_customer.reset_index(drop=True))


def test_churn_predictions_cover_active_customers_only(pipeline):
    engine, _ = pipeline

    assert _scalar(engine, (
        "SELECT COUNT(*) FROM churn_predictions p JOIN customers c USING (customer_id) "
        "WHERE c.is_churned = 1"
    )) == 0
    assert _scalar(engine, "SELECT COUNT(*) FROM churn_predictions") == _active_count(engine)


def test_recommendations_cover_active_customers_only(pipeline):
    engine, _ = pipeline

    assert _scalar(engine, (
        "SELECT COUNT(*) FROM recommendations r JOIN customers c USING (customer_id) "
        "WHERE c.is_churned = 1"
    )) == 0
    assert _scalar(engine, "SELECT COUNT(*) FROM recommendations") == _active_count(engine)


def test_churn_model_reports_out_of_fold_auc_without_perfect_separation(pipeline):
    """A leaked label shows up as near-perfect separation."""
    _, outcomes = pipeline
    summary = outcomes["ChurnAgent"]["churn_summary"]

    assert "cv_accuracy" not in summary
    assert 0.65 <= summary["roc_auc"] < 0.99


def test_churn_validation_flags_weak_discrimination():
    from app.agents.churn_agent import ChurnAgent

    is_valid, errors = ChurnAgent().validate_output({
        "rows_affected": 10,
        "input_count": 10,
        "churn_summary": {
            "tier_distribution": {"Critical": 2, "High": 2, "Medium": 3, "Low": 3},
            "avg_churn_probability": 0.2,
            "roc_auc": 0.55,
        },
    })

    assert not is_valid
    assert any("roc_auc" in error for error in errors)


def test_audit_measures_churn_coverage_against_active_customers(pipeline):
    engine, _ = pipeline
    with engine.connect() as connection:
        row = connection.execute(text(
            "SELECT expected_value, passed FROM audit_results "
            "WHERE check_name = 'churn_predictions_cover_customers'"
        )).one()
        failed = connection.execute(text(
            "SELECT check_name FROM audit_results WHERE passed = 0 AND ("
            "  check_category = 'completeness' OR check_name = 'rec_churn_customer_id_alignment')"
        )).scalars().all()

    assert row.expected_value == str(_active_count(engine))
    assert row.passed == 1
    assert failed == []


def test_narrative_risk_share_is_over_active_customers(pipeline):
    engine, _ = pipeline
    metrics = json.loads(_scalar(engine, (
        "SELECT supporting_metrics FROM executive_summaries "
        "WHERE summary_type = 'executive_overview'"
    )))

    assert metrics["high_risk_pct"] == round(
        metrics["high_risk_count"] / _active_count(engine) * 100, 1
    )


def test_query_answers_stay_strict_json_when_customers_lack_a_churn_score(engine):
    """FastAPI refuses NaN in a response, so a NULL average must become null."""
    from app.agents.query_agent import QueryAgent

    with engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO customers (customer_id, name, email, company, industry, company_size, "
            "plan_tier, signup_date, region, acquisition_channel, is_churned) VALUES "
            "('active', 'n', 'e', 'c', 'Technology', 's', 'p', '2025-01-01', 'r', 'x', 0), "
            "('gone', 'n', 'e', 'c', 'Retail', 's', 'p', '2025-01-01', 'r', 'x', 1)"
        ))
        connection.execute(text(
            "INSERT INTO churn_predictions (customer_id, churn_probability, risk_tier) "
            "VALUES ('active', 0.3, 'High')"
        ))

    result = QueryAgent().answer_question("How does churn vary by industry?", engine)

    assert result["query_status"] == "success"
    assert "NaN" not in result["structured_result"]


def test_customer_lookup_marks_churned_customers_instead_of_printing_nan(pipeline):
    from app.agents.query.customers import _handle_customer_lookup

    engine, _ = pipeline
    churned_id = _scalar(engine, "SELECT customer_id FROM customers WHERE is_churned = 1 LIMIT 1")

    result = _handle_customer_lookup(engine, {"query": churned_id})

    assert "churned" in result["answer_text"].lower()
    assert "nan" not in result["answer_text"].lower()
    json.dumps(result["structured_result"], allow_nan=False)
