"""Route tests for dashboard contracts and workspace-state handling."""

import pytest

from tests.helpers import create_workspace_with_token, workspace_session


@pytest.mark.asyncio
async def test_dashboard_data_is_refused_while_workspace_is_generating(client):
    from app.services.workspace_manager import update_workspace_status

    workspace, headers = await create_workspace_with_token(client, "Generating Test")
    workspace_session(workspace["id"]).close()
    update_workspace_status(workspace["id"], "generating")

    resp = await client.get("/api/overview/kpis", headers=headers)

    assert resp.status_code == 409
    assert resp.json()["detail"] == "This workspace is still being set up."


@pytest.mark.asyncio
async def test_overview_kpis_report_revenue_at_risk_not_anomalies(client):
    from app.models.churn_prediction import ChurnPrediction
    from app.models.subscription import Subscription

    workspace, headers = await create_workspace_with_token(client, "KPI Contract Test")
    db = workspace_session(workspace["id"])
    try:
        for customer_id, tier, mrr in (("a", "Critical", 500.0), ("b", "High", 250.0), ("c", "Low", 9000.0)):
            db.add(ChurnPrediction(customer_id=customer_id, churn_probability=0.5, risk_tier=tier))
            db.add(Subscription(
                subscription_id=f"s-{customer_id}", customer_id=customer_id, plan_tier="pro",
                mrr=mrr, start_date="2025-01-01", renewal_date="2026-01-01", payment_method="card",
            ))
        db.commit()
    finally:
        db.close()

    body = (await client.get("/api/overview/kpis", headers=headers)).json()

    assert "active_anomalies" not in body
    assert body["mrr_at_risk"]["value"] == "$750"
    assert body["churn_risk"]["trend"] == 0
    assert body["churn_risk"]["trend_label"] == "2 high/critical-risk accounts"


@pytest.mark.asyncio
async def test_overview_narrative_serves_the_narrative_agents_summary(client):
    from app.models.executive_summary import ExecutiveSummary

    workspace, headers = await create_workspace_with_token(client, "Narrative Test")
    workspace_session(workspace["id"]).close()

    # Without NarrativeAgent output the route builds a summary from live aggregates.
    fallback = (await client.get("/api/overview/narrative", headers=headers)).json()
    assert fallback["generated_at"] is None
    assert "customers" in fallback["executive_summary"]

    db = workspace_session(workspace["id"])
    try:
        db.add(ExecutiveSummary(
            summary_id="s1", summary_type="executive_overview", title="Executive Overview",
            summary_text="Agent-written overview.", priority=1, section_order=1,
            source_scope="global", narrative_version="template-v1",
            computed_at="2026-01-02T03:04:05+00:00",
        ))
        db.commit()
    finally:
        db.close()

    body = (await client.get("/api/overview/narrative", headers=headers)).json()
    assert body["executive_summary"] == "Agent-written overview."
    assert body["generated_at"] == "2026-01-02T03:04:05+00:00"
    assert all(metric["label"] != "Anomalies" for metric in body["key_metrics"])


@pytest.mark.asyncio
async def test_sentiment_summary_aggregates_topics_and_skips_malformed_rows(client):
    from app.models.sentiment_result import SentimentResult

    workspace, headers = await create_workspace_with_token(client, "Sentiment Test")
    db = workspace_session(workspace["id"])
    try:
        rows = (
            ("d1", 0.5, "positive", '["billing", "value"]'),
            ("d2", -0.5, "negative", '["billing"]'),
            ("d3", 0.0, "neutral", "not json"),
            ("d4", 0.0, "neutral", '{"billing": 1}'),
            ("d5", 0.0, "neutral", '[42, "value"]'),
        )
        for document_id, score, label, topics in rows:
            db.add(SentimentResult(
                document_id=document_id, document_type="ticket", customer_id="c",
                sentiment_score=score, sentiment_label=label, topics=topics,
            ))
        db.commit()
    finally:
        db.close()

    body = (await client.get("/api/sentiment/summary", headers=headers)).json()

    assert body["total"] == 5
    assert body["avg_score"] == 0.0
    assert body["distribution"] == {"positive": 1, "negative": 1, "neutral": 3}
    assert body["topics"] == [
        {"topic": "billing", "count": 2, "avg_sentiment": 0.0},
        {"topic": "value", "count": 2, "avg_sentiment": 0.25},
    ]


@pytest.mark.asyncio
async def test_top_recommendations_name_the_customer(client):
    from app.models.customer import Customer
    from app.models.recommendation import Recommendation

    workspace, headers = await create_workspace_with_token(client, "Recommendation Test")
    db = workspace_session(workspace["id"])
    try:
        db.add(Customer(
            customer_id="c1", name="Jordan Lee", email="j@example.com", company="Acme",
            industry="Technology", company_size="smb", plan_tier="starter",
            signup_date="2025-01-01", region="europe", acquisition_channel="organic",
        ))
        common = dict(
            action_code="escalate_to_cs", action_label="Escalate", action_category="retention",
            confidence="high", primary_driver="driver", reasoning="because",
            recommended_channel="phone", recommended_owner="customer_success",
            target_timeframe="immediate", recommendation_version="rules-v1", computed_at="now",
        )
        db.add(Recommendation(recommendation_id="r1", customer_id="c1", action_priority=1, urgency_score=90.0, **common))
        db.add(Recommendation(recommendation_id="r2", customer_id="gone", action_priority=2, urgency_score=99.0, **common))
        db.commit()
    finally:
        db.close()

    body = (await client.get("/api/recommendations/top?limit=5", headers=headers)).json()

    assert [(r["recommendation_id"], r["customer_name"], r["company"]) for r in body] == [
        ("r1", "Jordan Lee", "Acme"),
        ("r2", None, None),
    ]
