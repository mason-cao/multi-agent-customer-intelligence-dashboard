from collections import defaultdict

from fastapi import APIRouter, Depends, Query
from sqlalchemy import desc, func
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.models.churn_prediction import ChurnPrediction
from app.models.customer import Customer
from app.models.subscription import Subscription
from app.schemas.churn import (
    AtRiskCustomer,
    ChurnDistribution,
    ChurnModelCard,
    FeatureImportance,
)
from app.services.churn_model import build_churn_model_card
from app.services.exports import at_risk_csv, csv_attachment
from app.services.risk_factors import parse_risk_factors
from app.utils.error_handling import handle_errors

router = APIRouter(prefix="/api/churn", tags=["churn"])

TIER_ORDER = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3}


def _customer_mrr(db: Session):
    """Subquery: total MRR per customer across their subscriptions."""
    return (
        db.query(
            Subscription.customer_id,
            func.sum(Subscription.mrr).label("total_mrr"),
        )
        .group_by(Subscription.customer_id)
        .subquery()
    )


@router.get("/distribution", response_model=list[ChurnDistribution])
@handle_errors("get_churn_distribution")
def get_churn_distribution(db: Session = Depends(get_db)):
    """Risk tier counts and MRR at risk per tier, every tier listed once any
    customer is scored."""
    sub_mrr = _customer_mrr(db)

    rows = (
        db.query(
            ChurnPrediction.risk_tier,
            func.count(ChurnPrediction.customer_id).label("count"),
            func.coalesce(func.sum(sub_mrr.c.total_mrr), 0).label("mrr_at_risk"),
        )
        .outerjoin(
            sub_mrr, ChurnPrediction.customer_id == sub_mrr.c.customer_id
        )
        .group_by(ChurnPrediction.risk_tier)
        .all()
    )

    tiers = {
        r.risk_tier: {
            "risk_tier": r.risk_tier,
            "count": r.count,
            "mrr_at_risk": round(float(r.mrr_at_risk), 2),
        }
        for r in rows
    }
    if tiers:
        # Tiers follow absolute risk, so a healthy base can leave one empty.
        for tier in TIER_ORDER:
            tiers.setdefault(tier, {"risk_tier": tier, "count": 0, "mrr_at_risk": 0.0})
    return sorted(
        tiers.values(),
        key=lambda tier: TIER_ORDER.get(tier["risk_tier"], len(TIER_ORDER)),
    )


@router.get("/at-risk", response_model=list[AtRiskCustomer])
@handle_errors("get_at_risk_customers")
def get_at_risk_customers(
    db: Session = Depends(get_db),
    limit: int = Query(20, ge=1, le=100),
):
    """Top at-risk customers sorted by churn probability descending."""
    sub_mrr = _customer_mrr(db)

    rows = (
        db.query(
            ChurnPrediction.customer_id,
            Customer.name,
            Customer.company,
            ChurnPrediction.churn_probability,
            ChurnPrediction.risk_tier,
            ChurnPrediction.top_risk_factors,
            sub_mrr.c.total_mrr,
        )
        .join(Customer, ChurnPrediction.customer_id == Customer.customer_id)
        .outerjoin(
            sub_mrr, ChurnPrediction.customer_id == sub_mrr.c.customer_id
        )
        .order_by(desc(ChurnPrediction.churn_probability))
        .limit(limit)
        .all()
    )

    result = []
    for r in rows:
        factors = parse_risk_factors(r.top_risk_factors)
        top_factor = factors[0].get("descriptor") if factors else None
        result.append(
            {
                "customer_id": r.customer_id,
                "name": r.name,
                "company": r.company,
                "churn_probability": round(r.churn_probability, 4),
                "risk_tier": r.risk_tier,
                "top_risk_factor": top_factor or "N/A",
                "mrr": round(float(r.total_mrr or 0), 2),
            }
        )
    return result


@router.get("/feature-importance", response_model=list[FeatureImportance])
@handle_errors("get_feature_importance")
def get_feature_importance(db: Session = Depends(get_db)):
    """Average |SHAP| impact of each feature, over the customers for whom it
    is one of the top risk factors."""
    rows = (
        db.query(ChurnPrediction.top_risk_factors)
        .filter(ChurnPrediction.top_risk_factors.isnot(None))
        .all()
    )

    impacts: defaultdict[str, list[float]] = defaultdict(list)
    for (factors_json,) in rows:
        for factor in parse_risk_factors(factors_json):
            try:
                impact = abs(float(factor.get("importance", 0)))
            except (TypeError, ValueError):
                continue
            impacts[factor.get("feature", "")].append(impact)

    return sorted(
        (
            {"feature": name, "importance": round(sum(values) / len(values), 4)}
            for name, values in impacts.items()
        ),
        key=lambda item: -item["importance"],
    )


@router.get("/model", response_model=ChurnModelCard)
@handle_errors("get_churn_model")
def get_churn_model(db: Session = Depends(get_db)):
    """The latest churn model's horizon, ROC-AUC, training size, and top drivers."""
    return build_churn_model_card(db)


@router.get("/at-risk/export")
@handle_errors("export_at_risk_customers")
def export_at_risk_customers(db: Session = Depends(get_db)):
    """CSV of every scored customer, riskiest first, with their next action."""
    return csv_attachment(at_risk_csv(db), "at-risk-customers.csv")
