from fastapi import APIRouter, Depends, Query
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.models.customer import Customer
from app.models.recommendation import Recommendation
from app.schemas.recommendation import RecommendationItem, RecommendationSummary
from app.services.exports import csv_attachment, recommendations_csv
from app.utils.error_handling import handle_errors

router = APIRouter(prefix="/api/recommendations", tags=["recommendations"])


def _distribution(db: Session, column) -> dict:
    """Recommendation counts grouped by one column."""
    return dict(
        db.query(column, func.count(Recommendation.recommendation_id))
        .group_by(column)
        .all()
    )


@router.get("/summary", response_model=RecommendationSummary)
@handle_errors("get_recommendation_summary")
def get_recommendation_summary(db: Session = Depends(get_db)):
    """Recommendation totals and their breakdown by action, category, and so on."""
    total, avg_urgency = db.query(
        func.count(Recommendation.recommendation_id),
        func.coalesce(func.avg(Recommendation.urgency_score), 0.0),
    ).one()
    priority_distribution = _distribution(db, Recommendation.action_priority)

    return {
        "total_recommendations": total,
        "action_distribution": _distribution(db, Recommendation.action_label),
        "category_distribution": _distribution(db, Recommendation.action_category),
        "priority_distribution": {str(k): v for k, v in priority_distribution.items()},
        "confidence_distribution": _distribution(db, Recommendation.confidence),
        "avg_urgency": round(float(avg_urgency), 4),
        "timeframe_distribution": _distribution(db, Recommendation.target_timeframe),
    }


@router.get("/top", response_model=list[RecommendationItem])
@handle_errors("get_top_recommendations")
def get_top_recommendations(
    db: Session = Depends(get_db),
    limit: int = Query(20, ge=1, le=100),
):
    """Top recommendations by priority (ascending), then urgency (descending),
    each with the customer it applies to."""
    rows = (
        db.query(Recommendation, Customer.name, Customer.company)
        .outerjoin(Customer, Customer.customer_id == Recommendation.customer_id)
        .order_by(
            Recommendation.action_priority,
            Recommendation.urgency_score.desc(),
            Recommendation.recommendation_id,
        )
        .limit(limit)
        .all()
    )
    return [
        RecommendationItem.model_validate(recommendation).model_copy(
            update={"customer_name": name, "company": company}
        )
        for recommendation, name, company in rows
    ]


@router.get("/export")
@handle_errors("export_recommendations")
def export_recommendations(db: Session = Depends(get_db)):
    """CSV of every next-best action, most urgent first."""
    return csv_attachment(recommendations_csv(db), "recommendations.csv")
