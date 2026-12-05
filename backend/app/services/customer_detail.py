"""Customer 360 detail: one customer and the reasons behind each agent's output."""

from typing import Optional

from sqlalchemy.orm import Session

from app.models.churn_prediction import ChurnPrediction
from app.models.customer import Customer
from app.models.customer_feature import CustomerFeature
from app.models.customer_segment import CustomerSegment
from app.models.recommendation import Recommendation
from app.schemas.customer import (
    CustomerChurnDetail,
    CustomerDetail,
    CustomerFeatureDetail,
    CustomerProfile,
    CustomerRecommendationDetail,
    CustomerSegmentDetail,
    RiskFactor,
)
from app.services.risk_factors import parse_risk_factors


def _number(value) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def build_customer_detail(db: Session, customer_id: str) -> Optional[CustomerDetail]:
    customer = db.get(Customer, customer_id)
    if customer is None:
        return None

    features = db.get(CustomerFeature, customer_id)
    segment = db.get(CustomerSegment, customer_id)
    prediction = db.get(ChurnPrediction, customer_id)
    recommendation = (
        db.query(Recommendation)
        .filter(Recommendation.customer_id == customer_id)
        .order_by(Recommendation.action_priority, Recommendation.urgency_score.desc())
        .first()
    )

    return CustomerDetail(
        customer=CustomerProfile(
            customer_id=customer.customer_id, name=customer.name, email=customer.email,
            company=customer.company, industry=customer.industry,
            company_size=customer.company_size, plan_tier=customer.plan_tier,
            signup_date=customer.signup_date, region=customer.region,
            is_churned=bool(customer.is_churned), churned_date=customer.churned_date,
        ),
        features=CustomerFeatureDetail.model_validate(features, from_attributes=True)
        if features else None,
        segment=CustomerSegmentDetail(
            name=segment.segment_name,
            description=segment.segment_description,
            reason=segment.primary_reason,
        ) if segment else None,
        churn=CustomerChurnDetail(
            probability=prediction.churn_probability,
            risk_tier=prediction.risk_tier,
            explanation=prediction.explanation,
            factors=[
                RiskFactor(
                    feature=str(factor.get("feature", "")),
                    descriptor=str(factor.get("descriptor") or factor.get("feature", "")),
                    direction=str(factor.get("direction", "")),
                    value=_number(factor.get("value")),
                    importance=_number(factor.get("importance")),
                )
                for factor in parse_risk_factors(prediction.top_risk_factors)
            ],
        ) if prediction else None,
        recommendation=CustomerRecommendationDetail.model_validate(
            recommendation, from_attributes=True,
        ) if recommendation else None,
    )
