"""Tests for churn dashboard route resilience."""

import pytest

from tests.helpers import create_workspace_with_token, workspace_session


def _seed_churn_route_data(workspace_id: str):
    from app.models.churn_prediction import ChurnPrediction
    from app.models.customer import Customer

    db = workspace_session(workspace_id)
    customer_ids = ["test_bad_factors", "test_valid_factors"]
    try:
        db.query(ChurnPrediction).filter(
            ChurnPrediction.customer_id.in_(customer_ids)
        ).delete(synchronize_session=False)
        db.query(Customer).filter(
            Customer.customer_id.in_(customer_ids)
        ).delete(synchronize_session=False)

        db.add_all(
            [
                Customer(
                    customer_id="test_bad_factors",
                    name="Bad Factors",
                    email="bad@example.com",
                    company="Test Co",
                    industry="Technology",
                    company_size="SMB",
                    plan_tier="Pro",
                    signup_date="2024-01-01",
                    region="NA",
                    acquisition_channel="Direct",
                    is_churned=0,
                ),
                Customer(
                    customer_id="test_valid_factors",
                    name="Valid Factors",
                    email="valid@example.com",
                    company="Test Co",
                    industry="Technology",
                    company_size="SMB",
                    plan_tier="Pro",
                    signup_date="2024-01-01",
                    region="NA",
                    acquisition_channel="Direct",
                    is_churned=0,
                ),
                ChurnPrediction(
                    customer_id="test_bad_factors",
                    churn_probability=0.91,
                    risk_tier="Critical",
                    top_risk_factors="{bad-json",
                ),
                ChurnPrediction(
                    customer_id="test_valid_factors",
                    churn_probability=0.75,
                    risk_tier="High",
                    top_risk_factors=(
                        '[{"descriptor":"Low engagement","feature":"engagement_score",'
                        '"importance":"0.42"},"bad-item",{"feature":"ignored","importance":"bad"}]'
                    ),
                ),
            ]
        )
        db.commit()
    finally:
        db.close()

    return customer_ids


def _cleanup_churn_route_data(workspace_id: str, customer_ids: list[str]):
    from app.models.churn_prediction import ChurnPrediction
    from app.models.customer import Customer

    db = workspace_session(workspace_id)
    try:
        db.query(ChurnPrediction).filter(
            ChurnPrediction.customer_id.in_(customer_ids)
        ).delete(synchronize_session=False)
        db.query(Customer).filter(
            Customer.customer_id.in_(customer_ids)
        ).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()


@pytest.mark.asyncio
async def test_at_risk_customers_tolerates_malformed_risk_factors(client):
    workspace, headers = await create_workspace_with_token(client, "Churn Route Test")
    customer_ids = _seed_churn_route_data(workspace["id"])
    try:
        resp = await client.get("/api/churn/at-risk?limit=2", headers=headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body[0]["customer_id"] == "test_bad_factors"
        assert body[0]["top_risk_factor"] == "N/A"
        assert body[1]["top_risk_factor"] == "Low engagement"
    finally:
        _cleanup_churn_route_data(workspace["id"], customer_ids)


@pytest.mark.asyncio
async def test_feature_importance_tolerates_malformed_risk_factors(client):
    workspace, headers = await create_workspace_with_token(client, "Feature Route Test")
    customer_ids = _seed_churn_route_data(workspace["id"])
    try:
        resp = await client.get("/api/churn/feature-importance", headers=headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body == [{"feature": "engagement_score", "importance": 0.42}]
    finally:
        _cleanup_churn_route_data(workspace["id"], customer_ids)


def _record_churn_run(workspace_id: str, churn_summary: dict | None):
    import json

    from app.models.agent_run import AgentRun

    db = workspace_session(workspace_id)
    try:
        db.add(AgentRun(
            id="run-1", agent_name="churn", run_id="pipeline-1", status="completed",
            started_at="2026-01-01T00:00:00+00:00", completed_at="2026-01-01T00:00:05+00:00",
            output_summary=json.dumps({"rows_affected": 860, "validation_passed": True}),
            output_data=json.dumps({"churn_summary": churn_summary}) if churn_summary else None,
        ))
        db.commit()
    finally:
        db.close()


@pytest.mark.asyncio
async def test_model_card_reports_the_latest_churn_run(client):
    workspace, headers = await create_workspace_with_token(client, "Model Card")
    _record_churn_run(workspace["id"], {
        "scoring_version": "gb-v2-point-in-time", "model_type": "GradientBoostingClassifier",
        "prediction_horizon_days": 30, "roc_auc": 0.97, "avg_churn_probability": 0.0103,
        "training_snapshots": 2140, "training_churned": 140, "total_customers_scored": 860,
        "global_feature_importance": {"login frequency": 0.97, "customer tenure": 0.85, "NPS score": 0.01},
        "historical_churn_rate": 0.0118,
        "tier_thresholds": {"Critical": 0.0472, "High": 0.0236, "Medium": 0.0118},
    })

    body = (await client.get("/api/churn/model", headers=headers)).json()

    assert body["available"] is True
    assert body["roc_auc"] == 0.97
    assert body["prediction_horizon_days"] == 30
    assert body["customers_scored"] == 860
    assert body["trained_at"] == "2026-01-01T00:00:05+00:00"
    assert [f["feature"] for f in body["top_features"]] == [
        "login frequency", "customer tenure", "NPS score",
    ]
    assert body["historical_churn_rate"] == 0.0118
    assert body["tier_thresholds"] == {"Critical": 0.0472, "High": 0.0236, "Medium": 0.0118}


@pytest.mark.asyncio
async def test_model_card_says_so_when_no_model_was_recorded(client):
    workspace, headers = await create_workspace_with_token(client, "No Model")
    _record_churn_run(workspace["id"], None)

    body = (await client.get("/api/churn/model", headers=headers)).json()

    assert body["available"] is False
    assert body["roc_auc"] is None


def _seed_export_data(workspace_id: str):
    from app.models.churn_prediction import ChurnPrediction
    from app.models.customer import Customer
    from app.models.recommendation import Recommendation
    from app.models.subscription import Subscription

    db = workspace_session(workspace_id)
    try:
        for customer_id, name, probability, tier in (
            ("exp_low", "Low Risk Co", 0.01, "Low"),
            ("exp_high", "=HYPERLINK(\"http://evil.test\")", 0.62, "Critical"),
        ):
            db.add(Customer(
                customer_id=customer_id, name=name, email=f"{customer_id}@x.test", company="Co",
                industry="Retail", company_size="smb", plan_tier="starter",
                signup_date="2025-01-01", region="europe", acquisition_channel="organic",
                is_churned=0,
            ))
            db.add(ChurnPrediction(
                customer_id=customer_id, churn_probability=probability, risk_tier=tier,
                top_risk_factors='[{"descriptor": "declining login frequency"}]',
                explanation="Risk driven by declining login frequency (0).",
            ))
            db.add(Subscription(
                subscription_id=f"s-{customer_id}", customer_id=customer_id, plan_tier="starter",
                mrr=49.0, start_date="2025-01-01", renewal_date="2026-01-01", payment_method="card",
            ))
            db.add(Recommendation(
                recommendation_id=f"r-{customer_id}", customer_id=customer_id,
                action_code="retention_outreach", action_label="Retention Outreach",
                action_category="retention", action_priority=1 if tier == "Critical" else 4,
                urgency_score=70.0, confidence="high", primary_driver="driver",
                reasoning="-reasoning that starts with a minus", recommended_channel="phone",
                recommended_owner="Customer Success", target_timeframe="immediate",
                recommendation_version="rules-v1", computed_at="2026-01-01T00:00:00+00:00",
            ))
        db.commit()
    finally:
        db.close()


@pytest.mark.asyncio
async def test_at_risk_export_lists_every_scored_customer_riskiest_first(client):
    import csv
    import io

    workspace, headers = await create_workspace_with_token(client, "Export Risk")
    _seed_export_data(workspace["id"])

    response = await client.get("/api/churn/at-risk/export", headers=headers)
    rows = list(csv.DictReader(io.StringIO(response.text)))

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    assert [row["customer_id"] for row in rows] == ["exp_high", "exp_low"]
    assert rows[0]["recommended_action"] == "Retention Outreach"
    assert rows[0]["mrr"] == "49.0"
    # Spreadsheet formulas in customer data must not execute when opened.
    assert rows[0]["name"].startswith("'=")


@pytest.mark.asyncio
async def test_recommendation_export_lists_every_action_by_priority(client):
    import csv
    import io

    workspace, headers = await create_workspace_with_token(client, "Export Recs")
    _seed_export_data(workspace["id"])

    response = await client.get("/api/recommendations/export", headers=headers)
    rows = list(csv.DictReader(io.StringIO(response.text)))

    assert response.status_code == 200
    assert [row["customer_id"] for row in rows] == ["exp_high", "exp_low"]
    assert rows[0]["reasoning"] == "'-reasoning that starts with a minus"


@pytest.mark.asyncio
async def test_distribution_lists_every_tier_even_when_one_is_empty(client):
    """Tiers follow absolute risk, so a healthy base can leave one empty."""
    workspace, headers = await create_workspace_with_token(client, "Tier Gaps")
    _seed_export_data(workspace["id"])

    body = (await client.get("/api/churn/distribution", headers=headers)).json()

    assert [(tier["risk_tier"], tier["count"]) for tier in body] == [
        ("Critical", 1), ("High", 0), ("Medium", 0), ("Low", 1),
    ]
