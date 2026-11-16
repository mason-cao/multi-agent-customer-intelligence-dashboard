"""Per-customer feature queries for the BehaviorAgent.

Each function reads source tables through the caller's connection and returns
a DataFrame keyed by customer_id. Nothing here writes.
"""

from datetime import datetime, timedelta

import numpy as np
import pandas as pd
from sqlalchemy import text

from app.services.data_generation.definitions import END_DATE

# Recency features are measured back from the end of the synthetic data
# window, not from wall-clock time, so a workspace reads the same on any day.
REFERENCE_DATE = END_DATE

TREND_WEEKS = 12
# Weekly-login regression slope beyond which activity counts as trending.
TREND_SLOPE_THRESHOLD = 0.1

_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%S"


def _timestamp(value: datetime) -> str:
    return value.strftime(_TIMESTAMP_FORMAT)


def compute_event_features(conn, reference_date: datetime = REFERENCE_DATE) -> pd.DataFrame:
    """Login frequency, feature breadth, session length, and activity totals.

    One pass over behavior_events (the largest table) instead of one scan per
    feature.
    """
    return pd.read_sql(
        text(
            "SELECT customer_id, "
            "  SUM(CASE WHEN event_type = 'login' AND timestamp >= :d7 THEN 1 ELSE 0 END) "
            "    AS login_frequency_7d, "
            "  SUM(CASE WHEN event_type = 'login' AND timestamp >= :d30 THEN 1 ELSE 0 END) "
            "    AS login_frequency_30d, "
            "  COUNT(DISTINCT CASE WHEN event_type = 'feature_use' THEN feature_name END) "
            "    AS feature_usage_breadth, "
            "  AVG(CASE WHEN event_type = 'login' THEN session_duration_sec END) "
            "    AS session_duration_avg, "
            "  COUNT(*) AS total_event_count, "
            "  MAX(timestamp) AS last_active_at "
            "FROM behavior_events "
            "WHERE timestamp <= :ref "
            "GROUP BY customer_id"
        ),
        conn,
        params={
            "d7": _timestamp(reference_date - timedelta(days=7)),
            "d30": _timestamp(reference_date - timedelta(days=30)),
            "ref": _timestamp(reference_date),
        },
    )


def compute_login_trend(conn, reference_date: datetime = REFERENCE_DATE) -> pd.DataFrame:
    """Classify each customer's weekly login trend over the last 12 weeks.

    Weeks without a login count as zero. Fitting only the weeks that had
    activity (the previous behavior) hid drop-offs: a customer who stopped
    logging in halfway through the window looked flat instead of declining.
    Customers with no logins in the window are absent from the result.
    """
    window_start = reference_date - timedelta(weeks=TREND_WEEKS)
    weekly = pd.read_sql(
        text(
            "SELECT customer_id, "
            "  CAST((julianday(timestamp) - julianday(:start)) / 7 AS INTEGER) AS week_num, "
            "  COUNT(*) AS logins "
            "FROM behavior_events "
            "WHERE event_type = 'login' AND timestamp >= :start AND timestamp <= :ref "
            "GROUP BY customer_id, week_num"
        ),
        conn,
        params={"start": _timestamp(window_start), "ref": _timestamp(reference_date)},
    )
    if weekly.empty:
        return pd.DataFrame(columns=["customer_id", "trend_direction"])

    # A login at exactly the reference instant would land in a 13th bucket.
    weekly["week_num"] = weekly["week_num"].clip(upper=TREND_WEEKS - 1)
    counts = (
        weekly.pivot_table(
            index="customer_id", columns="week_num", values="logins",
            aggfunc="sum", fill_value=0,
        )
        .reindex(columns=range(TREND_WEEKS), fill_value=0)
    )

    # Least-squares slope in closed form for every customer at once.
    weeks = np.arange(TREND_WEEKS, dtype=float)
    centered = weeks - weeks.mean()
    slopes = counts.to_numpy(dtype=float) @ centered / (centered ** 2).sum()

    return pd.DataFrame({
        "customer_id": counts.index,
        "trend_direction": np.select(
            [slopes > TREND_SLOPE_THRESHOLD, slopes < -TREND_SLOPE_THRESHOLD],
            ["increasing", "declining"],
            default="stable",
        ),
    })


def compute_revenue_features(conn, reference_date: datetime = REFERENCE_DATE) -> pd.DataFrame:
    """Completed-order revenue, order count, recency, and average order value."""
    revenue = pd.read_sql(
        text(
            "SELECT customer_id, "
            "  SUM(CASE WHEN status = 'completed' THEN amount ELSE 0 END) AS total_revenue, "
            "  COUNT(CASE WHEN status = 'completed' THEN 1 END) AS order_count, "
            "  CAST(julianday(:ref) - julianday(MAX(order_date)) AS INTEGER) "
            "    AS days_since_last_order "
            "FROM orders "
            "GROUP BY customer_id"
        ),
        conn,
        params={"ref": reference_date.strftime("%Y-%m-%d")},
    )
    revenue["avg_order_value"] = (
        revenue["total_revenue"] / revenue["order_count"].clip(lower=1)
    ).round(2)
    revenue["total_revenue"] = revenue["total_revenue"].round(2)
    return revenue


def compute_support_features(conn, reference_date: datetime = REFERENCE_DATE) -> pd.DataFrame:
    """Ticket volume in the last 30 days and average resolution time."""
    support = pd.read_sql(
        text(
            "SELECT customer_id, "
            "  SUM(CASE WHEN created_at >= :d30 THEN 1 ELSE 0 END) "
            "    AS support_ticket_count_30d, "
            "  AVG(CASE WHEN resolution_status = 'resolved' AND resolved_at IS NOT NULL "
            "      THEN (julianday(resolved_at) - julianday(created_at)) * 24 END) "
            "    AS avg_resolution_hours "
            "FROM support_tickets "
            "WHERE created_at <= :ref "
            "GROUP BY customer_id"
        ),
        conn,
        params={
            "d30": _timestamp(reference_date - timedelta(days=30)),
            "ref": _timestamp(reference_date),
        },
    )
    support["avg_resolution_hours"] = support["avg_resolution_hours"].round(2)
    return support


def compute_tenure_features(conn, reference_date: datetime = REFERENCE_DATE) -> pd.DataFrame:
    """Days between signup and the reference date."""
    tenure = pd.read_sql(
        text(
            "SELECT customer_id, "
            "  MAX(0, CAST(julianday(:ref) - julianday(signup_date) AS INTEGER)) "
            "    AS tenure_days "
            "FROM customers"
        ),
        conn,
        params={"ref": reference_date.strftime("%Y-%m-%d")},
    )
    return tenure
