"""SegmentationAgent: rule-based value segments with a stated reason per customer.

Thresholds are percentiles of the workspace's own feature distribution, so the
same rules produce sensible segments at any company size.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Tuple

import numpy as np
import pandas as pd
from sqlalchemy import text

from app.agents.base import BaseAgent
from app.agents.segmentation.definitions import (
    FEATURE_COLS,
    SEGMENT_BY_CODE,
    SEGMENTATION_VERSION,
    SEGMENTS,
)
from app.db.outputs import replace_output


class SegmentationAgent(BaseAgent):

    @property
    def name(self) -> str:
        return "segmentation"

    def run(self, db) -> Dict[str, Any]:
        df = pd.read_sql(
            text("SELECT " + ", ".join(FEATURE_COLS) + " FROM customer_features"),
            db.connection(),
        )
        self._logger.info("loaded_features", rows=len(df))

        if df.empty:
            return {
                "status": "failed",
                "rows_affected": 0,
                "tokens_used": 0,
                "model_used": None,
                "error": "customer_features table is empty — BehaviorAgent may have failed",
            }

        thresholds = _compute_thresholds(df)
        self._logger.info(
            "thresholds_computed",
            thresholds={k: round(v, 2) for k, v in thresholds.items()},
        )

        df["segment_code"] = _assign_segments(df, thresholds)

        segments = _build_output(df, thresholds)

        replace_output(db, "customer_segments", segments)

        dist = segments.groupby("segment_name")["customer_id"].count().to_dict()

        merged = segments.merge(
            df[["customer_id", "total_revenue", "engagement_score"]],
            on="customer_id",
        )
        avg_rev = (
            merged.groupby("segment_name")["total_revenue"]
            .mean()
            .round(2)
            .to_dict()
        )
        avg_eng = (
            merged.groupby("segment_name")["engagement_score"]
            .mean()
            .round(4)
            .to_dict()
        )

        self._logger.info("segmentation_complete", distribution=dist)

        return {
            "status": "completed",
            "rows_affected": len(segments),
            "input_count": len(df),
            "tokens_used": 0,
            "model_used": None,
            "segment_summary": {
                "segmentation_version": SEGMENTATION_VERSION,
                "distribution": dist,
                "avg_revenue_by_segment": avg_rev,
                "avg_engagement_by_segment": avg_eng,
                "thresholds_used": {
                    k: round(v, 4) for k, v in thresholds.items()
                },
            },
        }

    def validate_output(
        self, output: Dict[str, Any]
    ) -> Tuple[bool, List[str]]:
        errors = []

        rows = output.get("rows_affected", 0)
        input_count = output.get("input_count", 0)
        if rows == 0:
            errors.append("No rows written to customer_segments")
        elif input_count > 0 and rows < input_count * 0.9:
            errors.append(f"Expected ~{input_count} rows, got {rows}")

        summary = output.get("segment_summary", {})
        dist = summary.get("distribution", {})

        # All 5 segments should be represented
        expected = {s["name"] for s in SEGMENTS}
        present = set(dist.keys())
        missing = expected - present
        if missing:
            errors.append(f"Missing segments: {missing}")

        # No segment should exceed 40% or fall below 5%
        total = sum(dist.values()) if dist else 0
        if total > 0:
            for seg_name, count in dist.items():
                frac = count / total
                if frac > 0.40:
                    errors.append(
                        f"Segment '{seg_name}' exceeds 40% at {frac:.1%}"
                    )
                if frac < 0.05:
                    errors.append(
                        f"Segment '{seg_name}' below 5% at {frac:.1%}"
                    )

        return (len(errors) == 0, errors)


def _compute_thresholds(df: pd.DataFrame) -> Dict[str, float]:
    """Derive percentile-based thresholds from the feature distribution."""
    return {
        "revenue_p75": float(df["total_revenue"].quantile(0.75)),
        "revenue_p50": float(df["total_revenue"].quantile(0.50)),
        "revenue_p25": float(df["total_revenue"].quantile(0.25)),
        "engagement_p60": float(df["engagement_score"].quantile(0.60)),
        "engagement_p40": float(df["engagement_score"].quantile(0.40)),
        "recency_p50": float(df["days_since_last_order"].quantile(0.50)),
        "order_count_p50": float(df["order_count"].quantile(0.50)),
    }


def _assign_segments(
    df: pd.DataFrame, t: Dict[str, float]
) -> np.ndarray:
    """Assign segment codes via waterfall rules (vectorized).

    Rules are evaluated in priority order — first match wins.
    ``np.select`` short-circuits on the first True condition per row.
    """
    rev = df["total_revenue"]
    eng = df["engagement_score"]
    rec = df["days_since_last_order"]
    orders = df["order_count"]

    conditions = [
        # Champions: high revenue + high engagement + recent activity
        (rev >= t["revenue_p75"])
        & (eng >= t["engagement_p60"])
        & (rec <= t["recency_p50"]),
        # Loyal: solid revenue + good purchase frequency
        (rev >= t["revenue_p50"]) & (orders >= t["order_count_p50"]),
        # Growth: recent activity + moderate engagement
        (rec <= t["recency_p50"]) & (eng >= t["engagement_p40"]),
        # At Risk: had value but declining signals
        (rev >= t["revenue_p25"])
        & ((rec > t["recency_p50"]) | (eng < t["engagement_p40"])),
    ]
    choices = ["champions", "loyal", "growth", "at_risk"]

    return np.select(conditions, choices, default="dormant")


def _build_output(
    df: pd.DataFrame, thresholds: Dict[str, float]
) -> pd.DataFrame:
    """Build the full output DataFrame with metadata and per-customer reasons."""
    now = datetime.now(timezone.utc).isoformat()
    rows: List[Dict[str, Any]] = []

    for row in df.to_dict("records"):
        code = row["segment_code"]
        seg = SEGMENT_BY_CODE[code]
        reason = _explain_assignment(row, code, thresholds)

        rows.append(
            {
                "customer_id": row["customer_id"],
                "segment_id": seg["id"],
                "segment_code": code,
                "segment_name": seg["name"],
                "segment_description": seg["description"],
                "primary_reason": reason,
                "segmentation_version": SEGMENTATION_VERSION,
                "computed_at": now,
            }
        )

    return pd.DataFrame(rows)


def _explain_assignment(
    row: Dict[str, Any], code: str, thresholds: Dict[str, float]
) -> str:
    """Generate a human-readable reason for this customer's segment."""
    rev = row["total_revenue"]
    eng = row["engagement_score"]
    rec = int(row["days_since_last_order"])
    orders = int(row["order_count"])

    if code == "champions":
        return (
            f"High revenue (${rev:,.0f}), strong engagement ({eng:.2f}), "
            f"and recent activity ({rec}d ago)"
        )

    if code == "loyal":
        return (
            f"Solid revenue (${rev:,.0f}) with {orders} orders "
            f"and engagement of {eng:.2f}"
        )

    if code == "growth":
        return (
            f"Recent activity ({rec}d ago) with moderate engagement "
            f"({eng:.2f}) and room to expand"
        )

    if code == "at_risk":
        issues: List[str] = []
        if rec > thresholds["recency_p50"]:
            issues.append(f"stale activity ({rec}d since last purchase)")
        if eng < thresholds["engagement_p40"]:
            issues.append(f"low engagement ({eng:.2f})")
        issue_text = " and ".join(issues) if issues else "declining signals"
        return f"Revenue of ${rev:,.0f} but {issue_text}"

    # dormant
    return (
        f"Low engagement ({eng:.2f}), {rec}d since last purchase, "
        f"${rev:,.0f} total revenue"
    )
