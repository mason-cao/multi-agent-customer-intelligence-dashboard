"""Tests for the customers list route, including search."""

import pytest

from tests.helpers import create_workspace_with_token, workspace_session


def _seed_customers(workspace_id: str):
    from app.models.customer import Customer

    customer_ids = ["cust_search_a", "cust_search_b", "cust_search_c"]
    rows = [
        Customer(
            customer_id="cust_search_a",
            name="Jordan Lee",
            email="jordan@acme.test",
            company="Acme Analytics",
            industry="Technology",
            company_size="smb",
            plan_tier="starter",
            signup_date="2024-08-01",
            region="north_america",
            acquisition_channel="organic",
            is_churned=0,
        ),
        Customer(
            customer_id="cust_search_b",
            name="Priya Patel",
            email="priya@borealis.test",
            company="Borealis Health",
            industry="Healthcare",
            company_size="enterprise",
            plan_tier="enterprise",
            signup_date="2024-09-15",
            region="europe",
            acquisition_channel="referral",
            is_churned=0,
        ),
        Customer(
            customer_id="cust_search_c",
            name="Sam Ortiz",
            email="sam@acmecorp.test",
            company="Acme Corp",
            industry="Retail",
            company_size="startup",
            plan_tier="free",
            signup_date="2024-10-20",
            region="latam",
            acquisition_channel="paid_search",
            is_churned=0,
        ),
    ]

    db = workspace_session(workspace_id)
    try:
        db.query(Customer).filter(Customer.customer_id.in_(customer_ids)).delete(
            synchronize_session=False
        )
        db.add_all(rows)
        db.commit()
    finally:
        db.close()


@pytest.mark.asyncio
async def test_customers_search_filters_by_name_and_company(client):
    workspace, headers = await create_workspace_with_token(client, "Customer Search Test")
    _seed_customers(workspace["id"])

    # No filter returns everyone
    resp = await client.get("/api/customers", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["total"] == 3

    # Company match (case-insensitive substring) narrows the list and total
    resp = await client.get("/api/customers?q=acme", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 2
    assert {c["customer_id"] for c in body["customers"]} == {
        "cust_search_a",
        "cust_search_c",
    }

    # Name match
    resp = await client.get("/api/customers?q=priya", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    assert body["customers"][0]["name"] == "Priya Patel"

    # No match returns an empty page, not an error
    resp = await client.get("/api/customers?q=zzz-no-match", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["total"] == 0


def _seed_customer_detail(workspace_id: str):
    import json

    from app.models.churn_prediction import ChurnPrediction
    from app.models.customer import Customer
    from app.models.customer_feature import CustomerFeature
    from app.models.customer_segment import CustomerSegment
    from app.models.recommendation import Recommendation

    db = workspace_session(workspace_id)
    try:
        db.add_all([
            Customer(
                customer_id="detail_active", name="Avery Chen", email="avery@helio.test",
                company="HelioWorks", industry="Finance", company_size="smb", plan_tier="starter",
                signup_date="2025-06-01", region="europe", acquisition_channel="organic", is_churned=0,
            ),
            Customer(
                customer_id="detail_gone", name="Riley Park", email="riley@gone.test",
                company="Gone Inc", industry="Retail", company_size="startup", plan_tier="free",
                signup_date="2024-08-01", region="latam", acquisition_channel="paid_search",
                is_churned=1, churned_date="2025-03-01",
            ),
            CustomerFeature(
                customer_id="detail_active", engagement_score=0.21, total_revenue=900.0,
                order_count=3, days_since_last_order=64, login_frequency_30d=0,
                support_ticket_count_30d=2, tenure_days=213,
            ),
            CustomerSegment(
                customer_id="detail_active", segment_id=3, segment_code="at_risk",
                segment_name="At Risk", primary_reason="No purchase in 64 days",
            ),
            ChurnPrediction(
                customer_id="detail_active", churn_probability=0.42, risk_tier="Critical",
                explanation="Risk driven by declining login frequency (0).",
                top_risk_factors=json.dumps([
                    {"feature": "login frequency", "importance": 1.2, "value": 0,
                     "direction": "increases risk", "descriptor": "declining login frequency"},
                    "not-a-factor",
                ]),
            ),
            Recommendation(
                recommendation_id="rec-1", customer_id="detail_active", action_code="retention_outreach",
                action_label="Retention Outreach", action_category="retention", action_priority=1,
                urgency_score=71.0, confidence="high", primary_driver="Critical churn risk (42.0%)",
                reasoning="Critical churn risk with low engagement.", recommended_channel="phone",
                recommended_owner="Customer Success", target_timeframe="immediate",
                recommendation_version="rules-v1", computed_at="2026-01-01T00:00:00+00:00",
            ),
        ])
        db.commit()
    finally:
        db.close()


@pytest.mark.asyncio
async def test_customer_detail_explains_the_churn_score(client):
    workspace, headers = await create_workspace_with_token(client, "Customer Detail")
    _seed_customer_detail(workspace["id"])

    body = (await client.get("/api/customers/detail_active", headers=headers)).json()

    assert body["customer"]["name"] == "Avery Chen"
    assert body["features"]["tenure_days"] == 213
    assert body["segment"]["reason"] == "No purchase in 64 days"
    assert body["churn"]["probability"] == 0.42
    assert body["churn"]["explanation"].startswith("Risk driven by")
    assert [f["descriptor"] for f in body["churn"]["factors"]] == ["declining login frequency"]
    assert body["recommendation"]["action_label"] == "Retention Outreach"


@pytest.mark.asyncio
async def test_churned_customer_detail_has_no_churn_score(client):
    workspace, headers = await create_workspace_with_token(client, "Churned Detail")
    _seed_customer_detail(workspace["id"])

    body = (await client.get("/api/customers/detail_gone", headers=headers)).json()

    assert body["customer"]["is_churned"] is True
    assert body["customer"]["churned_date"] == "2025-03-01"
    assert body["churn"] is None
    assert body["recommendation"] is None


@pytest.mark.asyncio
async def test_unknown_customer_detail_is_404(client):
    workspace, headers = await create_workspace_with_token(client, "Missing Detail")
    workspace_session(workspace["id"]).close()

    response = await client.get("/api/customers/nobody", headers=headers)

    assert response.status_code == 404
