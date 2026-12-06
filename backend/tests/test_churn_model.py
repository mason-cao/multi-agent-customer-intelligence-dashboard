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


def _run_pipeline(directory, **generation):
    """Generate a workspace into `directory` and run every agent on it."""
    from app.services.data_generation.dataset import generate_dataset
    from app.services.pipeline import execute_pipeline

    engine = create_engine(f"sqlite:///{directory / 'ws.db'}")
    Base.metadata.create_all(engine)
    generate_dataset(engine, **generation)
    outcomes = {
        outcome.spec.label: outcome.output
        for outcome in execute_pipeline(sessionmaker(bind=engine))
    }
    return engine, outcomes


@pytest.fixture(scope="module")
def pipeline(tmp_path_factory):
    """One generated workspace with every agent run, shared by this module."""
    engine, outcomes = _run_pipeline(
        tmp_path_factory.mktemp("churn"), customer_count=400, churn_rate=0.2, seed=7,
    )
    yield engine, outcomes
    engine.dispose()


@pytest.fixture(scope="module")
def thousand_customer_pipeline(tmp_path_factory):
    """1,000 customers at 14% churn with the default seed."""
    engine, outcomes = _run_pipeline(
        tmp_path_factory.mktemp("thousand"), customer_count=1000, churn_rate=0.14, seed=42,
    )
    yield engine, outcomes
    engine.dispose()


def _generated_customers(count: int, churn_rate: float, seed: int = 0) -> pd.DataFrame:
    from faker import Faker

    from app.services.data_generation.customers import generate_customers

    fake = Faker()
    fake.seed_instance(seed)
    return generate_customers(np.random.default_rng(seed), fake, count, churn_rate)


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


def test_churn_continues_after_a_customers_first_year():
    """Churn that stopped at 300 days of tenure left every established
    customer with zero risk, so risk tiers were assigned among ties."""
    customers = _generated_customers(2000, 0.3)
    churned = customers[customers["is_churned"] == 1]
    tenure_at_churn = (
        pd.to_datetime(churned["churned_date"]) - pd.to_datetime(churned["signup_date"])
    ).dt.days

    assert tenure_at_churn.max() > 365


def test_realized_churn_matches_the_configured_rate():
    customers = _generated_customers(2000, 0.14)

    assert customers["is_churned"].sum() == int(2000 * 0.14)


def test_some_active_customers_are_due_to_churn_after_the_window():
    from app.services.data_generation.definitions import END_DATE

    customers = _generated_customers(2000, 0.14)
    planned = pd.to_datetime(customers["planned_churn_date"])
    active = customers["is_churned"] == 0

    assert (active & planned.notna()).sum() > 0
    assert (planned[active & planned.notna()] > END_DATE).all()
    # The planned date is generator state, never a recorded churn.
    assert customers.loc[active, "churned_date"].isna().all()


def test_customers_due_to_churn_soon_are_fading_when_the_window_ends():
    from app.services.data_generation.activity import generate_events
    from app.services.data_generation.definitions import END_DATE

    customers = _generated_customers(3000, 0.2)
    events = pd.concat(generate_events(customers, np.random.default_rng(1)))
    recent = events[pd.to_datetime(events["timestamp"]) >= END_DATE - pd.Timedelta(days=60)]
    recent_events = recent.groupby("customer_id").size()

    planned = pd.to_datetime(customers["planned_churn_date"])
    active = customers["is_churned"] == 0
    due_soon = customers.loc[active & (planned <= END_DATE + pd.Timedelta(days=90)), "customer_id"]
    staying = customers.loc[active & planned.isna(), "customer_id"]

    assert len(due_soon) >= 5
    assert recent_events.reindex(due_soon, fill_value=0).mean() < (
        0.5 * recent_events.reindex(staying, fill_value=0).mean()
    )


def test_dormant_customer_with_busy_sessions_is_reengaged_not_upsold():
    """Event engagement can stay high while purchases lapse; growth offers to
    a lapsed (Dormant) account are what the audit's consistency check forbids."""
    from app.agents.recommendation.rules import _evaluate_rules

    customer = {
        "risk_tier": "Low", "churn_probability": 0.001, "value_tier": "medium",
        "payment_failures_90d": 0, "mrr": 149.0, "auto_renew": 1,
        "sentiment_category": "neutral", "avg_sentiment": 0.0,
        "support_burden": "low", "support_ticket_count_30d": 0,
        "segment_code": "dormant", "segment_name": "Dormant",
        "tenure_days": 400, "engagement_level": "high", "engagement_score": 0.52,
        "plan_tier": "starter", "total_revenue": 900.0, "days_since_last_order": 93,
    }

    action, _, _ = _evaluate_rules(customer, top_plan="enterprise")

    assert action == "reengagement_campaign"


def test_healthy_champion_in_critical_tier_is_rewarded_not_escalated():
    """A satisfied Champion gets no retention pressure, even at Critical risk."""
    from app.agents.recommendation.rules import _evaluate_rules

    customer = {
        "risk_tier": "Critical", "churn_probability": 0.08, "value_tier": "high",
        "payment_failures_90d": 0, "mrr": 499.0, "auto_renew": 1,
        "sentiment_category": "positive", "avg_sentiment": 0.36,
        "support_burden": "low", "support_ticket_count_30d": 0,
        "segment_code": "champions", "segment_name": "Champions",
        "tenure_days": 200, "engagement_level": "medium", "engagement_score": 0.45,
        "plan_tier": "enterprise", "total_revenue": 5891.0, "days_since_last_order": 12,
    }

    action, _, _ = _evaluate_rules(customer, top_plan="enterprise")

    assert action == "loyalty_reward"


def test_audit_finds_no_inconsistencies_on_a_generated_workspace(thousand_customer_pipeline):
    """A healthy Champion gets no retention actions, and Dormant accounts get no
    growth offers."""
    engine, _ = thousand_customer_pipeline
    with engine.connect() as connection:
        failed = connection.execute(text(
            "SELECT check_name FROM audit_results WHERE passed = 0"
        )).scalars().all()

    assert failed == []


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


def _set_reference_date(engine, value: str):
    with engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO workspace_context (key, value) VALUES ('reference_date', :value)"
        ), {"value": value})


def test_features_are_measured_at_the_workspaces_own_data_end(engine):
    """Imported data does not end where the synthetic window does."""
    from app.agents.behavior_agent import BehaviorAgent

    with engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO customers (customer_id, name, email, company, industry, company_size, "
            "plan_tier, signup_date, region, acquisition_channel, is_churned) VALUES "
            "('c1', 'n', 'e', 'c', 'i', 's', 'p', '2023-01-01', 'r', 'x', 0)"
        ))
    _logins(engine, [("c1", "2023-06-20T10:00:00"), ("c1", "2023-06-28T10:00:00")])
    _set_reference_date(engine, "2023-07-01")

    with sessionmaker(bind=engine)() as db:
        BehaviorAgent().execute(db)
    with engine.connect() as connection:
        logins = connection.execute(text(
            "SELECT login_frequency_30d FROM customer_features WHERE customer_id = 'c1'"
        )).scalar_one()

    assert logins == 2


def test_churn_model_reports_the_reference_date_it_scored_at(pipeline):
    _, outcomes = pipeline

    assert outcomes["ChurnAgent"]["churn_summary"]["reference_date"] == "2025-12-31"


def test_risk_tiers_compare_each_score_with_the_usual_churn_rate():
    from app.agents.churn.explanations import _assign_tiers

    tiers = _assign_tiers(np.array([0.001, 0.0099, 0.01, 0.019, 0.02, 0.039, 0.04, 0.5]), 0.01)

    assert list(tiers) == ["Low", "Low", "Medium", "Medium", "High", "High", "Critical", "Critical"]


def test_no_critical_customer_is_at_or_below_the_usual_churn_rate(pipeline):
    """The top 15% of a skewed score distribution reaches far below the usual
    rate; a Critical customer must be at real risk, not merely ranked high."""
    engine, outcomes = pipeline
    summary = outcomes["ChurnAgent"]["churn_summary"]
    rate = summary["historical_churn_rate"]
    with engine.connect() as connection:
        scores = pd.read_sql(text("SELECT churn_probability, risk_tier FROM churn_predictions"), connection)

    # Stored rates and probabilities are rounded to four decimals, so k times
    # the stored rate can be off by up to (k + 1) half-units.
    assert 0 < rate < 1
    assert summary["tier_thresholds"] == {
        tier: pytest.approx(multiple * rate, abs=(multiple + 1) * 6e-5)
        for tier, multiple in (("Critical", 4), ("High", 2), ("Medium", 1))
    }
    lowest = scores.groupby("risk_tier")["churn_probability"].min()
    assert lowest["Critical"] >= summary["tier_thresholds"]["Critical"] - 1e-4
    assert scores.loc[scores["risk_tier"] == "Low", "churn_probability"].max() <= rate + 1e-4


def test_churn_validation_accepts_a_mostly_low_risk_base():
    from app.agents.churn_agent import ChurnAgent

    is_valid, errors = ChurnAgent().validate_output({
        "rows_affected": 100,
        "input_count": 100,
        "churn_summary": {
            "tier_distribution": {"Critical": 4, "Low": 96},
            "historical_churn_rate": 0.012,
            "avg_churn_probability": 0.011,
            "roc_auc": 0.9,
        },
    })

    assert is_valid, errors


def test_churn_validation_requires_a_usual_churn_rate():
    from app.agents.churn_agent import ChurnAgent

    is_valid, errors = ChurnAgent().validate_output({
        "rows_affected": 10,
        "input_count": 10,
        "churn_summary": {
            "tier_distribution": {"Low": 10},
            "historical_churn_rate": 0.0,
            "avg_churn_probability": 0.01,
            "roc_auc": 0.9,
        },
    })

    assert not is_valid
    assert any("historical_churn_rate" in error for error in errors)
