"""Aggregates behind the Overview page.

Everything is computed in SQL. The routes used to pull every order and signup
into Python on each request, which grew linearly with workspace size.
"""

from datetime import date, timedelta

from sqlalchemy import Integer, case, cast, func
from sqlalchemy.orm import Session

from app.models.churn_prediction import ChurnPrediction
from app.models.customer import Customer
from app.models.executive_summary import ExecutiveSummary
from app.models.order import Order
from app.models.sentiment_result import SentimentResult
from app.models.subscription import Subscription
from app.models.workspace_context import WorkspaceContext
from app.schemas.overview import (
    KpiCard,
    NarrativeMetric,
    NarrativeResponse,
    OverviewKpis,
    OverviewTrends,
    TrendPoint,
)
from app.utils.formatting import format_currency

HIGH_RISK_TIERS = ("High", "Critical")
REVENUE_WINDOW_DAYS = 30
TREND_WEEKS = 8
# Document-level label thresholds, shared with the sentiment agent.
SENTIMENT_POSITIVE = 0.20
SENTIMENT_NEGATIVE = -0.20
ELEVATED_CHURN_PCT = 20.0

# SQLite's date() yields NULL for anything it cannot parse, so malformed
# order dates drop out of every comparison and aggregate below.
_ORDER_DAY = func.date(Order.order_date)
_COMPLETED = Order.status == "completed"


def _latest_order_day(db: Session) -> str | None:
    """Most recent completed-order day. Windows are anchored here, not to
    wall-clock time, because synthetic data ends at a fixed date."""
    return db.query(func.max(_ORDER_DAY)).filter(_COMPLETED).scalar()


def _days_before(day: str, days: int):
    return func.date(day, f"-{days} days")


def recent_revenue(db: Session) -> tuple[float, float]:
    """Completed-order revenue for the latest 30 days and its % change
    against the 30 days before that."""
    latest = _latest_order_day(db)
    if latest is None:
        return 0.0, 0.0

    cutoff = _days_before(latest, REVENUE_WINDOW_DAYS)
    prior_cutoff = _days_before(latest, 2 * REVENUE_WINDOW_DAYS)
    current, prior = (
        db.query(
            func.coalesce(func.sum(case((_ORDER_DAY >= cutoff, Order.amount), else_=0.0)), 0.0),
            func.coalesce(
                func.sum(case(
                    ((_ORDER_DAY >= prior_cutoff) & (_ORDER_DAY < cutoff), Order.amount),
                    else_=0.0,
                )),
                0.0,
            ),
        )
        .filter(_COMPLETED)
        .one()
    )
    trend = (current - prior) / prior * 100 if prior > 0 else 0.0
    return float(current), float(trend)


def _risk_snapshot(db: Session) -> tuple[float, int, float]:
    """Average churn probability, high/critical account count, and their MRR."""
    is_high_risk = ChurnPrediction.risk_tier.in_(HIGH_RISK_TIERS)
    avg_churn, high_risk = db.query(
        func.coalesce(func.avg(ChurnPrediction.churn_probability), 0.0),
        func.coalesce(func.sum(case((is_high_risk, 1), else_=0)), 0),
    ).one()
    mrr_at_risk = (
        db.query(func.coalesce(func.sum(Subscription.mrr), 0.0))
        .join(ChurnPrediction, ChurnPrediction.customer_id == Subscription.customer_id)
        .filter(is_high_risk)
        .scalar()
    )
    return float(avg_churn), int(high_risk), float(mrr_at_risk)


def _avg_sentiment(db: Session) -> float:
    return float(db.query(func.avg(SentimentResult.sentiment_score)).scalar() or 0.0)


def _customer_count(db: Session) -> int:
    return db.query(func.count(Customer.customer_id)).scalar() or 0


def build_kpis(db: Session) -> OverviewKpis:
    monthly_revenue, revenue_trend = recent_revenue(db)
    avg_churn, high_risk, mrr_at_risk = _risk_snapshot(db)

    return OverviewKpis(
        total_customers=KpiCard(
            label="Total Customers",
            value=_customer_count(db),
            trend_label="all accounts",
        ),
        monthly_revenue=KpiCard(
            label="Monthly Revenue",
            value=format_currency(monthly_revenue),
            trend=round(revenue_trend, 1),
            trend_label="% vs prior 30d",
        ),
        churn_risk=KpiCard(
            label="Avg 30-Day Churn Risk",
            value=f"{avg_churn * 100:.1f}%",
            trend_label=f"{high_risk:,} high/critical-risk accounts",
        ),
        avg_sentiment=KpiCard(
            label="Avg Sentiment",
            value=round(_avg_sentiment(db), 2),
            trend_label="across all feedback",
        ),
        mrr_at_risk=KpiCard(
            label="MRR at Risk",
            value=format_currency(mrr_at_risk),
            trend_label="high/critical-risk accounts",
        ),
    )


def build_trends(db: Session, weeks: int = TREND_WEEKS) -> OverviewTrends:
    """Weekly completed-order revenue and cumulative customer counts for the
    last `weeks` weeks of the data window, oldest first."""
    latest = _latest_order_day(db)
    if latest is None:
        return OverviewTrends(revenue=[], customers=[])

    # Bucket 0 is the most recent 7 days, counting back from the latest order.
    weeks_ago = cast((func.julianday(latest) - func.julianday(_ORDER_DAY)) / 7, Integer)
    revenue_by_week = dict(
        db.query(weeks_ago, func.sum(Order.amount))
        .filter(_COMPLETED, _ORDER_DAY > _days_before(latest, 7 * weeks))
        .group_by(weeks_ago)
        .all()
    )

    week_ends = [
        date.fromisoformat(latest) - timedelta(days=7 * back)
        for back in range(weeks - 1, -1, -1)
    ]
    signup_day = func.date(Customer.signup_date)
    customers_by_week = db.query(*[
        func.coalesce(func.sum(case((signup_day <= end.isoformat(), 1), else_=0)), 0)
        for end in week_ends
    ]).one()

    return OverviewTrends(
        revenue=[
            TrendPoint(
                period=end.isoformat(),
                value=round(float(revenue_by_week.get(weeks - 1 - index) or 0.0), 2),
            )
            for index, end in enumerate(week_ends)
        ],
        customers=[
            TrendPoint(period=end.isoformat(), value=float(count))
            for end, count in zip(week_ends, customers_by_week)
        ],
    )


def _sentiment_label(score: float) -> str:
    if score > SENTIMENT_POSITIVE:
        return "positive"
    if score < SENTIMENT_NEGATIVE:
        return "negative"
    return "neutral"


def build_narrative(db: Session) -> NarrativeResponse:
    """Headline summary for the Overview page.

    The summary text is the NarrativeAgent's executive overview. That agent is
    non-critical, so when its output is missing a one-sentence summary is
    built from the live aggregates instead of leaving the card empty.
    """
    total = _customer_count(db)
    avg_churn, high_risk, mrr_at_risk = _risk_snapshot(db)
    avg_sentiment = _avg_sentiment(db)
    churn_pct = avg_churn * 100
    sentiment_label = _sentiment_label(avg_sentiment)

    highlights: list[str] = []
    concerns: list[str] = []

    if churn_pct < ELEVATED_CHURN_PCT:
        highlights.append(f"Overall churn risk is manageable at {churn_pct:.1f}%")
    else:
        concerns.append(f"Elevated churn risk at {churn_pct:.1f}% across the customer base")

    sentiment_line = f"Customer sentiment is {sentiment_label} (avg score: {avg_sentiment:.2f})"
    (highlights if sentiment_label == "positive" else concerns).append(sentiment_line)

    if high_risk > 0:
        concerns.append(
            f"{high_risk:,} customers flagged as high or critical churn risk, "
            f"holding {format_currency(mrr_at_risk)} in monthly recurring revenue"
        )

    overview = (
        db.query(ExecutiveSummary.summary_text, ExecutiveSummary.computed_at)
        .filter(ExecutiveSummary.summary_type == "executive_overview")
        .first()
    )
    if overview:
        summary, generated_at = overview.summary_text, overview.computed_at
    else:
        context = dict(db.query(WorkspaceContext.key, WorkspaceContext.value).all())
        company = context.get("company_name") or "the platform"
        summary = (
            f"Across {total:,} customers, {company} shows a {churn_pct:.1f}% average "
            f"30-day churn probability among active accounts, with {sentiment_label} "
            f"overall sentiment. "
            f"{high_risk:,} accounts are flagged as high or critical risk."
        )
        generated_at = None

    return NarrativeResponse(
        executive_summary=summary,
        key_metrics=[
            NarrativeMetric(label="Total Customers", value=total),
            NarrativeMetric(label="Avg Churn Probability", value=f"{churn_pct:.1f}%"),
            NarrativeMetric(label="Avg Sentiment", value=round(avg_sentiment, 2)),
            NarrativeMetric(label="High-Risk Accounts", value=high_risk),
            NarrativeMetric(label="MRR at Risk", value=format_currency(mrr_at_risk)),
        ],
        highlights=highlights,
        concerns=concerns,
        generated_at=generated_at,
    )
