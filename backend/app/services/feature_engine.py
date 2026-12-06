"""Per-customer feature queries, measured as of a point in time.

Each function reads source tables through the caller's connection and returns
a DataFrame keyed by customer_id. `as_of` is either one datetime for every
customer (the BehaviorAgent's current snapshot) or a DataFrame of
customer_id and as_of, which lets the churn model measure each customer at
its own cutoff. Both forms run the same SQL, so training and scoring features
cannot drift apart. Nothing here writes to workspace tables.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

import numpy as np
import pandas as pd
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.services.data_generation.definitions import END_DATE

# Recency features are measured back from the end of a workspace's data, not
# from wall-clock time, so a workspace reads the same on any day. Generated data
# ends at END_DATE; an imported workspace records its own end.
REFERENCE_DATE = END_DATE

TREND_WEEKS = 12
# Weekly-login regression slope beyond which activity counts as trending.
TREND_SLOPE_THRESHOLD = 0.1

_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%S"
_DATE_FORMAT = "%Y-%m-%d"

AsOf = datetime | pd.DataFrame


def workspace_reference_date(conn) -> datetime:
    """The end of this workspace's data: workspace_context.reference_date,
    or the synthetic window's end when none is recorded."""
    try:
        value = conn.execute(text(
            "SELECT value FROM workspace_context WHERE key = 'reference_date'"
        )).scalar()
    except SQLAlchemyError:
        value = None
    if value:
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            pass
    return REFERENCE_DATE


@contextmanager
def _cutoffs(conn, as_of: AsOf, source_table: str) -> Iterator[None]:
    """Expose each customer's cutoff and window bounds as `feature_as_of`.

    With a single datetime, every customer present in `source_table` gets that
    cutoff, matching what a plain WHERE clause on the date would select. The
    temp table lives on the caller's connection and is dropped afterwards.
    """
    if isinstance(as_of, pd.DataFrame):
        frame = as_of[["customer_id", "as_of"]]
    else:
        frame = pd.read_sql(
            text(f"SELECT DISTINCT customer_id FROM {source_table}"), conn,
        ).assign(as_of=as_of)

    cutoff = pd.to_datetime(frame["as_of"])
    rows = pd.DataFrame({
        "customer_id": frame["customer_id"].astype(str),
        "ref": cutoff.dt.strftime(_TIMESTAMP_FORMAT),
        "ref_day": cutoff.dt.strftime(_DATE_FORMAT),
        "d7": (cutoff - pd.Timedelta(days=7)).dt.strftime(_TIMESTAMP_FORMAT),
        "d30": (cutoff - pd.Timedelta(days=30)).dt.strftime(_TIMESTAMP_FORMAT),
        "trend_start": (cutoff - pd.Timedelta(weeks=TREND_WEEKS)).dt.strftime(_TIMESTAMP_FORMAT),
    })

    conn.execute(text("DROP TABLE IF EXISTS temp.feature_as_of"))
    conn.execute(text(
        "CREATE TEMP TABLE feature_as_of ("
        "  customer_id TEXT PRIMARY KEY, ref TEXT NOT NULL, ref_day TEXT NOT NULL,"
        "  d7 TEXT NOT NULL, d30 TEXT NOT NULL, trend_start TEXT NOT NULL)"
    ))
    try:
        if not rows.empty:
            conn.execute(
                text(
                    "INSERT INTO feature_as_of (customer_id, ref, ref_day, d7, d30, trend_start) "
                    "VALUES (:customer_id, :ref, :ref_day, :d7, :d30, :trend_start)"
                ),
                rows.to_dict("records"),
            )
        yield
    finally:
        conn.execute(text("DROP TABLE IF EXISTS temp.feature_as_of"))


def compute_event_features(conn, as_of: AsOf = REFERENCE_DATE) -> pd.DataFrame:
    """Login frequency, feature breadth, session length, and activity totals.

    One pass over behavior_events (the largest table) instead of one scan per
    feature.
    """
    with _cutoffs(conn, as_of, "behavior_events"):
        return pd.read_sql(
            text(
                "SELECT e.customer_id, "
                "  SUM(CASE WHEN e.event_type = 'login' AND e.timestamp >= t.d7 THEN 1 ELSE 0 END) "
                "    AS login_frequency_7d, "
                "  SUM(CASE WHEN e.event_type = 'login' AND e.timestamp >= t.d30 THEN 1 ELSE 0 END) "
                "    AS login_frequency_30d, "
                "  COUNT(DISTINCT CASE WHEN e.event_type = 'feature_use' THEN e.feature_name END) "
                "    AS feature_usage_breadth, "
                "  AVG(CASE WHEN e.event_type = 'login' THEN e.session_duration_sec END) "
                "    AS session_duration_avg, "
                "  COUNT(*) AS total_event_count, "
                "  MAX(e.timestamp) AS last_active_at "
                "FROM behavior_events e "
                "JOIN feature_as_of t ON t.customer_id = e.customer_id "
                "WHERE e.timestamp <= t.ref "
                "GROUP BY e.customer_id"
            ),
            conn,
        )


def compute_login_trend(conn, as_of: AsOf = REFERENCE_DATE) -> pd.DataFrame:
    """Classify each customer's weekly login trend over the last 12 weeks.

    Weeks without a login count as zero, so a customer who stops logging in
    halfway through the window reads as declining rather than flat.
    Customers with no logins in the window are absent from the result.
    """
    with _cutoffs(conn, as_of, "behavior_events"):
        weekly = pd.read_sql(
            text(
                "SELECT e.customer_id, "
                "  CAST((julianday(e.timestamp) - julianday(t.trend_start)) / 7 AS INTEGER) "
                "    AS week_num, "
                "  COUNT(*) AS logins "
                "FROM behavior_events e "
                "JOIN feature_as_of t ON t.customer_id = e.customer_id "
                "WHERE e.event_type = 'login' "
                "  AND e.timestamp >= t.trend_start AND e.timestamp <= t.ref "
                "GROUP BY e.customer_id, week_num"
            ),
            conn,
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


def compute_revenue_features(conn, as_of: AsOf = REFERENCE_DATE) -> pd.DataFrame:
    """Completed-order revenue, order count, recency, and average order value."""
    with _cutoffs(conn, as_of, "orders"):
        revenue = pd.read_sql(
            text(
                "SELECT o.customer_id, "
                "  SUM(CASE WHEN o.status = 'completed' THEN o.amount ELSE 0 END) AS total_revenue, "
                "  COUNT(CASE WHEN o.status = 'completed' THEN 1 END) AS order_count, "
                "  CAST(julianday(t.ref_day) - julianday(MAX(o.order_date)) AS INTEGER) "
                "    AS days_since_last_order "
                "FROM orders o "
                "JOIN feature_as_of t ON t.customer_id = o.customer_id "
                "WHERE o.order_date <= t.ref_day "
                "GROUP BY o.customer_id, t.ref_day"
            ),
            conn,
        )
    revenue["avg_order_value"] = (
        revenue["total_revenue"] / revenue["order_count"].clip(lower=1)
    ).round(2)
    revenue["total_revenue"] = revenue["total_revenue"].round(2)
    return revenue


def compute_support_features(conn, as_of: AsOf = REFERENCE_DATE) -> pd.DataFrame:
    """Ticket volume in the last 30 days and average resolution time."""
    with _cutoffs(conn, as_of, "support_tickets"):
        support = pd.read_sql(
            text(
                "SELECT s.customer_id, "
                "  SUM(CASE WHEN s.created_at >= t.d30 THEN 1 ELSE 0 END) "
                "    AS support_ticket_count_30d, "
                "  AVG(CASE WHEN s.resolution_status = 'resolved' AND s.resolved_at IS NOT NULL "
                "      THEN (julianday(s.resolved_at) - julianday(s.created_at)) * 24 END) "
                "    AS avg_resolution_hours "
                "FROM support_tickets s "
                "JOIN feature_as_of t ON t.customer_id = s.customer_id "
                "WHERE s.created_at <= t.ref "
                "GROUP BY s.customer_id"
            ),
            conn,
        )
    # All-NULL when no ticket was resolved yet; pandas then reads None objects.
    support["avg_resolution_hours"] = pd.to_numeric(support["avg_resolution_hours"]).round(2)
    return support


def compute_tenure_features(conn, as_of: AsOf = REFERENCE_DATE) -> pd.DataFrame:
    """Days between signup and the reference date."""
    with _cutoffs(conn, as_of, "customers"):
        return pd.read_sql(
            text(
                "SELECT c.customer_id, "
                "  MAX(0, CAST(julianday(t.ref_day) - julianday(c.signup_date) AS INTEGER)) "
                "    AS tenure_days "
                "FROM customers c "
                "JOIN feature_as_of t ON t.customer_id = c.customer_id"
            ),
            conn,
        )


def compute_sentiment_features(conn, as_of: AsOf = REFERENCE_DATE) -> pd.DataFrame:
    """Average scored sentiment and latest NPS rating, from documents dated
    no later than the cutoff. Needs the SentimentAgent's sentiment_results."""
    with _cutoffs(conn, as_of, "customers"):
        sentiment = pd.read_sql(
            text(
                "SELECT sr.customer_id, AVG(sr.sentiment_score) AS avg_sentiment "
                "FROM sentiment_results sr "
                "JOIN feature_as_of t ON t.customer_id = sr.customer_id "
                "LEFT JOIN feedback f "
                "  ON sr.document_type = 'feedback' AND f.feedback_id = sr.document_id "
                "LEFT JOIN support_tickets st "
                "  ON sr.document_type = 'ticket' AND st.ticket_id = sr.document_id "
                "WHERE COALESCE(f.submitted_at, st.created_at) <= t.ref "
                "GROUP BY sr.customer_id"
            ),
            conn,
        )
        nps = pd.read_sql(
            text(
                "SELECT f.customer_id, f.rating AS nps_score, f.submitted_at "
                "FROM feedback f "
                "JOIN feature_as_of t ON t.customer_id = f.customer_id "
                "WHERE f.channel = 'nps_survey' AND f.rating IS NOT NULL "
                "  AND f.submitted_at <= t.ref"
            ),
            conn,
        )
    latest_nps = (
        nps.sort_values("submitted_at")
        .groupby("customer_id", as_index=False)["nps_score"]
        .last()
    )
    return sentiment.merge(latest_nps, on="customer_id", how="outer")
