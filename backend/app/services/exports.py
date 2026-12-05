"""CSV exports of the churn and recommendation tables.

Cells are written so a spreadsheet will not run them: with imported data, a
customer name like =HYPERLINK(...) is real input, so text that a spreadsheet
would read as a formula gets a leading apostrophe.
"""

import csv
import io
from collections.abc import Iterable, Sequence

from fastapi import Response
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.churn_prediction import ChurnPrediction
from app.models.customer import Customer
from app.models.recommendation import Recommendation
from app.models.subscription import Subscription
from app.services.risk_factors import parse_risk_factors

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _cell(value):
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def _to_csv(columns: Sequence[str], rows: Iterable[Sequence]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(columns)
    for row in rows:
        writer.writerow([_cell(value) for value in row])
    return buffer.getvalue()


def csv_attachment(text: str, filename: str) -> Response:
    return Response(
        content=text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def at_risk_csv(db: Session) -> str:
    """Every scored (active) customer, riskiest first, with their next action."""
    mrr = (
        db.query(Subscription.customer_id, func.sum(Subscription.mrr).label("mrr"))
        .group_by(Subscription.customer_id)
        .subquery()
    )
    rows = (
        db.query(
            ChurnPrediction.customer_id, Customer.name, Customer.company, Customer.email,
            ChurnPrediction.risk_tier, ChurnPrediction.churn_probability, mrr.c.mrr,
            ChurnPrediction.top_risk_factors, ChurnPrediction.explanation,
            Recommendation.action_label, Recommendation.target_timeframe,
        )
        .join(Customer, Customer.customer_id == ChurnPrediction.customer_id)
        .outerjoin(mrr, mrr.c.customer_id == ChurnPrediction.customer_id)
        .outerjoin(Recommendation, Recommendation.customer_id == ChurnPrediction.customer_id)
        .order_by(ChurnPrediction.churn_probability.desc(), ChurnPrediction.customer_id)
        .all()
    )
    return _to_csv(
        ["customer_id", "name", "company", "email", "risk_tier", "churn_probability_30d",
         "mrr", "top_risk_factor", "explanation", "recommended_action", "timeframe"],
        (
            (
                r.customer_id, r.name, r.company, r.email, r.risk_tier,
                round(r.churn_probability, 4), round(float(r.mrr or 0), 2),
                next(iter(parse_risk_factors(r.top_risk_factors)), {}).get("descriptor", ""),
                r.explanation or "", r.action_label or "", r.target_timeframe or "",
            )
            for r in rows
        ),
    )


def recommendations_csv(db: Session) -> str:
    """Every next-best action, most urgent first."""
    rows = (
        db.query(Recommendation, Customer.name, Customer.company)
        .outerjoin(Customer, Customer.customer_id == Recommendation.customer_id)
        .order_by(
            Recommendation.action_priority,
            Recommendation.urgency_score.desc(),
            Recommendation.recommendation_id,
        )
        .all()
    )
    return _to_csv(
        ["customer_id", "name", "company", "action", "category", "priority", "urgency",
         "confidence", "primary_driver", "reasoning", "channel", "owner", "timeframe"],
        (
            (
                rec.customer_id, name or "", company or "", rec.action_label, rec.action_category,
                rec.action_priority, round(rec.urgency_score, 1), rec.confidence,
                rec.primary_driver, rec.reasoning, rec.recommended_channel,
                rec.recommended_owner, rec.target_timeframe,
            )
            for rec, name, company in rows
        ),
    )
