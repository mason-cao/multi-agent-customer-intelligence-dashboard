"""Support tickets and customer feedback, shaped by churn and the outage window."""

from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from app.services.data_generation.definitions import (
    FEEDBACK_CHANNELS,
    FEEDBACK_TEMPLATES,
    OUTAGE_END,
    OUTAGE_START,
    TICKET_CATEGORIES,
    TICKET_TEMPLATES,
    TIMESTAMP_FORMAT,
    iter_lifetimes,
    uid,
)

# Ticket category mix, in TICKET_CATEGORIES order (billing, technical,
# feature_request, bug_report, onboarding, cancellation).
OUTAGE_CATEGORY_WEIGHTS = [0.10, 0.35, 0.05, 0.35, 0.05, 0.10]
NEAR_CHURN_CATEGORY_WEIGHTS = [0.25, 0.15, 0.05, 0.10, 0.05, 0.40]
BASELINE_CATEGORY_WEIGHTS = [0.20, 0.25, 0.15, 0.15, 0.15, 0.10]

PRIORITIES = ["low", "medium", "high", "urgent"]
OUTAGE_PRIORITY_WEIGHTS = [0.10, 0.25, 0.35, 0.30]
BASELINE_PRIORITY_WEIGHTS = [0.30, 0.35, 0.25, 0.10]

RESOLUTION_STATUSES = ["open", "in_progress", "resolved", "escalated"]
RESOLUTION_STATUS_WEIGHTS = [0.10, 0.10, 0.70, 0.10]

# Feedback mood mix (positive, neutral, negative) and the rating range each
# mood maps to.
SENTIMENT_BUCKETS = ["positive", "neutral", "negative"]
OUTAGE_SENTIMENT_WEIGHTS = [0.15, 0.25, 0.60]
NEAR_CHURN_SENTIMENT_WEIGHTS = [0.10, 0.20, 0.70]
BASELINE_SENTIMENT_WEIGHTS = [0.50, 0.30, 0.20]
RATING_RANGE = {"positive": (7, 10), "neutral": (5, 7), "negative": (1, 5)}


def _during_outage(moment: datetime, include_outage: bool) -> bool:
    return include_outage and OUTAGE_START <= moment <= OUTAGE_END


def generate_tickets(
    customers: pd.DataFrame, rng: np.random.Generator, include_outage: bool = True
) -> pd.DataFrame:
    """Support tickets; customers on their way out file more, and outage-window
    tickets skew technical and urgent."""
    rows = []
    for life in iter_lifetimes(customers):
        num_tickets = int(rng.poisson(3.5 if life.churn_prone else 2.0))

        for _ in range(num_tickets):
            created = life.signup + timedelta(days=int(rng.uniform(0, life.active_days)))
            outage = _during_outage(created, include_outage)

            if outage:
                category_weights = OUTAGE_CATEGORY_WEIGHTS
            elif life.churn_prone and (life.planned_end - created).days < 30:
                category_weights = NEAR_CHURN_CATEGORY_WEIGHTS
            else:
                category_weights = BASELINE_CATEGORY_WEIGHTS

            category = rng.choice(TICKET_CATEGORIES, p=category_weights)
            text = rng.choice(TICKET_TEMPLATES[category])

            resolved_at = None
            resolution_status = rng.choice(RESOLUTION_STATUSES, p=RESOLUTION_STATUS_WEIGHTS)
            if resolution_status == "resolved":
                resolved_at = (
                    created + timedelta(hours=int(rng.exponential(48)))
                ).strftime(TIMESTAMP_FORMAT)

            rows.append({
                "ticket_id": uid(rng),
                "customer_id": life.customer["customer_id"],
                "created_at": created.strftime(TIMESTAMP_FORMAT),
                "resolved_at": resolved_at,
                "category": category,
                "priority": rng.choice(
                    PRIORITIES,
                    p=OUTAGE_PRIORITY_WEIGHTS if outage else BASELINE_PRIORITY_WEIGHTS,
                ),
                "subject": text[:60] + ("..." if len(text) > 60 else ""),
                "text": text,
                "resolution_status": resolution_status,
            })
    return pd.DataFrame(rows)


def generate_feedback(
    customers: pd.DataFrame, rng: np.random.Generator, include_outage: bool = True
) -> pd.DataFrame:
    """Rated feedback; mood sours during the outage and in the two months
    before a customer churns, even when that falls after the window."""
    rows = []
    for life in iter_lifetimes(customers):
        num_feedback = int(rng.poisson(1.8 if life.churn_prone else 1.5))

        for _ in range(num_feedback):
            submitted = life.signup + timedelta(days=int(rng.uniform(0, life.active_days)))

            if _during_outage(submitted, include_outage):
                sentiment_weights = OUTAGE_SENTIMENT_WEIGHTS
            elif life.churn_prone and (life.planned_end - submitted).days < 60:
                sentiment_weights = NEAR_CHURN_SENTIMENT_WEIGHTS
            else:
                sentiment_weights = BASELINE_SENTIMENT_WEIGHTS

            sentiment_bucket = rng.choice(SENTIMENT_BUCKETS, p=sentiment_weights)
            text = rng.choice(FEEDBACK_TEMPLATES[sentiment_bucket])

            lo, hi = RATING_RANGE[sentiment_bucket]
            rating = int(rng.uniform(lo, hi + 1))

            rows.append({
                "feedback_id": uid(rng),
                "customer_id": life.customer["customer_id"],
                "submitted_at": submitted.strftime(TIMESTAMP_FORMAT),
                "channel": rng.choice(FEEDBACK_CHANNELS),
                "rating": min(rating, 10),
                "text": text,
            })
    return pd.DataFrame(rows)
