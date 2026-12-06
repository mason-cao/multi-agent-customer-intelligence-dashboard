"""BehaviorAgent: one feature row per customer in customer_features.

Deterministic (SQL + pandas, no LLM). Reads behavior_events, orders,
support_tickets, and customers; has no upstream agent dependencies.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Tuple

import pandas as pd
from sqlalchemy import text

from app.agents.base import BaseAgent
from app.db.outputs import replace_output
from app.services.feature_engine import (
    compute_event_features,
    compute_login_trend,
    compute_revenue_features,
    compute_support_features,
    compute_tenure_features,
    workspace_reference_date,
)

# Bump when features, weights, or computation logic changes.
BEHAVIOR_VERSION = "features-v3"

# Value for customers with no source rows behind a feature. last_active_at
# stays NULL: there is no honest timestamp for a customer with no events.
FEATURE_DEFAULTS = {
    "login_frequency_7d": 0,
    "login_frequency_30d": 0,
    "feature_usage_breadth": 0,
    "session_duration_avg": 0.0,
    "trend_direction": "stable",
    "total_revenue": 0.0,
    "order_count": 0,
    "days_since_last_order": 999,
    "avg_order_value": 0.0,
    "support_ticket_count_30d": 0,
    "avg_resolution_hours": 0.0,
    "total_event_count": 0,
    "tenure_days": 0,
}

INTEGER_FEATURES = [
    "login_frequency_7d", "login_frequency_30d", "feature_usage_breadth",
    "order_count", "days_since_last_order", "support_ticket_count_30d",
    "total_event_count", "tenure_days",
]

TREND_SCORES = {"increasing": 1.0, "stable": 0.5, "declining": 0.0}


class BehaviorAgent(BaseAgent):

    @property
    def name(self) -> str:
        return "behavior"

    def run(self, db) -> Dict[str, Any]:
        conn = db.connection()

        features = pd.read_sql(text("SELECT customer_id FROM customers"), conn)
        as_of = workspace_reference_date(conn)
        customer_count = len(features)
        self._logger.info("computing_features", customers=customer_count)

        for compute in (
            compute_event_features,
            compute_login_trend,
            compute_revenue_features,
            compute_support_features,
            compute_tenure_features,
        ):
            features = features.merge(compute(conn, as_of), on="customer_id", how="left")

        features = features.fillna(FEATURE_DEFAULTS)
        features[INTEGER_FEATURES] = features[INTEGER_FEATURES].astype(int)
        features["engagement_score"] = _engagement_score(features)

        # SentimentAgent fills these in after it scores feedback and tickets.
        features["avg_sentiment"] = None
        features["nps_score"] = None
        features["computed_at"] = datetime.now(timezone.utc).isoformat()

        replace_output(db, "customer_features", features)

        summary = {
            "behavior_version": BEHAVIOR_VERSION,
            "avg_engagement_score": round(float(features["engagement_score"].mean()), 4),
            "trend_distribution": features["trend_direction"].value_counts().to_dict(),
            "avg_login_30d": round(float(features["login_frequency_30d"].mean()), 2),
            "avg_revenue": round(float(features["total_revenue"].mean()), 2),
            "avg_tenure_days": round(float(features["tenure_days"].mean()), 1),
            "avg_total_events": round(float(features["total_event_count"].mean()), 1),
            "avg_resolution_hours": round(float(features["avg_resolution_hours"].mean()), 2),
        }
        self._logger.info("behavior_complete", summary=summary)

        return {
            "status": "completed",
            "rows_affected": len(features),
            "input_count": customer_count,
            "tokens_used": 0,
            "model_used": None,
            "feature_summary": summary,
        }

    def validate_output(
        self, output: Dict[str, Any]
    ) -> Tuple[bool, List[str]]:
        errors: List[str] = []

        rows = output.get("rows_affected", 0)
        input_count = output.get("input_count", 0)
        if rows == 0:
            errors.append("No rows written to customer_features")
        elif input_count > 0 and rows < input_count * 0.9:
            errors.append(f"Expected ~{input_count} rows, got {rows}")

        summary = output.get("feature_summary", {})

        avg_eng = summary.get("avg_engagement_score", -1)
        if not (0.0 <= avg_eng <= 1.0):
            errors.append(f"avg_engagement_score out of range [0,1]: {avg_eng}")

        invalid = set(summary.get("trend_distribution", {})) - set(TREND_SCORES)
        if invalid:
            errors.append(f"Invalid trend_direction values: {invalid}")

        avg_tenure = summary.get("avg_tenure_days", 0)
        if avg_tenure <= 0:
            errors.append(f"avg_tenure_days should be positive: {avg_tenure}")

        return (len(errors) == 0, errors)


def _min_max(series: pd.Series) -> pd.Series:
    """Scale to [0, 1]; a constant column carries no signal, so it maps to 0.5."""
    low, high = series.min(), series.max()
    if high == low:
        return pd.Series(0.5, index=series.index)
    return (series - low) / (high - low)


def _engagement_score(features: pd.DataFrame) -> pd.Series:
    """Weighted blend in [0, 1]: 30% logins, 30% feature breadth, 20% session
    length, 20% login trend."""
    score = (
        0.3 * _min_max(features["login_frequency_30d"].astype(float))
        + 0.3 * _min_max(features["feature_usage_breadth"].astype(float))
        + 0.2 * _min_max(features["session_duration_avg"].astype(float))
        + 0.2 * features["trend_direction"].map(TREND_SCORES).fillna(0.5)
    )
    return score.clip(0.0, 1.0).round(4)
