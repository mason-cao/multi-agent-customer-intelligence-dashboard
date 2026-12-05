"""Orders, behavioral events, and campaigns for a generated customer base."""

from collections.abc import Iterator
from datetime import timedelta

import numpy as np
import pandas as pd

from app.services.data_generation.definitions import (
    DATE_FORMAT,
    EVENT_TYPE_WEIGHTS,
    EVENT_TYPES,
    FEATURES,
    MRR_BY_TIER,
    iter_lifetimes,
    uid,
    uids,
)

ORDER_CATEGORIES = ["base_subscription", "add_on", "professional_services", "overage"]
ORDER_CATEGORY_WEIGHTS = [0.50, 0.25, 0.15, 0.10]
ORDER_STATUSES = ["completed", "refunded", "failed"]
ORDER_STATUS_WEIGHTS = [0.92, 0.05, 0.03]

# Per company size: events per active day (low, high) and the number of
# distinct features used (low inclusive, high exclusive). Enterprises log in
# less often but use more of the product; startups are the reverse.
EVENT_PROFILES = {
    "enterprise": ((0.10, 0.40), (5, 10)),
    "mid_market": ((0.15, 0.50), (3, 8)),
    "smb": ((0.15, 0.50), (3, 8)),
    "startup": ((0.30, 0.80), (2, 5)),
}
MIN_EVENTS_PER_CUSTOMER = 5
# Events are the largest table by two orders of magnitude. Generating them a
# few hundred customers at a time keeps peak memory flat as workspaces grow.
EVENT_BATCH_CUSTOMERS = 400


def generate_orders(
    customers: pd.DataFrame, rng: np.random.Generator
) -> pd.DataFrame:
    """Orders spread over each customer's active lifetime, sized by plan tier."""
    rows = []
    for life in iter_lifetimes(customers):
        tier = life.customer["plan_tier"]
        base_amount = MRR_BY_TIER.get(tier, 49)
        num_orders = max(1, int(rng.poisson(2 if tier == "free" else 8)))

        for _ in range(num_orders):
            order_date = life.signup + timedelta(days=int(rng.uniform(0, life.active_days)))
            # Seasonal swing of +/-15%, peaking in January.
            seasonal = 1.0 + 0.15 * np.cos(2 * np.pi * (order_date.month - 1) / 12)
            amount = max(0, base_amount * seasonal * rng.lognormal(0, 0.3))

            rows.append({
                "order_id": uid(rng),
                "customer_id": life.customer["customer_id"],
                "order_date": order_date.strftime(DATE_FORMAT),
                "amount": round(amount, 2),
                "product_category": rng.choice(ORDER_CATEGORIES, p=ORDER_CATEGORY_WEIGHTS),
                "status": rng.choice(ORDER_STATUSES, p=ORDER_STATUS_WEIGHTS),
            })
    return pd.DataFrame(rows)


def generate_events(
    customers: pd.DataFrame, rng: np.random.Generator
) -> Iterator[pd.DataFrame]:
    """Yield behavioral events in batches of customers.

    Every draw is vectorized across a whole batch. The row-at-a-time loop this
    replaces spent most of a workspace's generation time here and held every
    event in memory as a Python dict.
    """
    lifetimes = list(iter_lifetimes(customers))
    for start in range(0, len(lifetimes), EVENT_BATCH_CUSTOMERS):
        yield _event_batch(lifetimes[start:start + EVENT_BATCH_CUSTOMERS], rng)


def _event_batch(lifetimes: list, rng: np.random.Generator) -> pd.DataFrame:
    n_customers = len(lifetimes)
    active_days = np.array([life.active_days for life in lifetimes])
    planned_days = np.array([life.planned_days for life in lifetimes])
    leaving = np.array([life.churn_prone for life in lifetimes])
    profiles = [EVENT_PROFILES.get(life.customer["company_size"], EVENT_PROFILES["startup"])
                for life in lifetimes]
    rate_low, rate_high = np.array([rate for rate, _ in profiles]).T
    breadth_low, breadth_high = np.array([breadth for _, breadth in profiles]).T

    events_per_day = rng.uniform(rate_low, rate_high)
    feature_breadth = rng.integers(breadth_low, breadth_high)
    event_counts = np.maximum(MIN_EVENTS_PER_CUSTOMER, (events_per_day * planned_days).astype(int))

    # One entry per event, pointing back at its customer.
    owner = np.repeat(np.arange(n_customers), event_counts)

    # Retained customers are active evenly across their lifetime; customers on
    # their way out front-load activity and fade before they leave. For those
    # due to leave after the window, activity past its end is never observed.
    lifetime_fraction = np.where(
        leaving[owner], rng.beta(2, 5, len(owner)), rng.uniform(0, 1, len(owner)),
    )
    day_offsets = (lifetime_fraction * planned_days[owner]).astype(int)
    observed = day_offsets < active_days[owner]
    owner, day_offsets = owner[observed], day_offsets[observed]
    total = len(owner)
    signups = np.array([life.signup for life in lifetimes], dtype="datetime64[s]")
    timestamps = (
        signups[owner]
        + day_offsets.astype("timedelta64[D]")
        + rng.integers(8, 20, total).astype("timedelta64[h]")
        + rng.integers(0, 60, total).astype("timedelta64[m]")
    )

    event_types = np.array(EVENT_TYPES)[rng.choice(len(EVENT_TYPES), size=total, p=EVENT_TYPE_WEIGHTS)]
    is_feature_use = event_types == "feature_use"
    is_login = event_types == "login"

    # Each customer uses a fixed random subset of features: shuffle the catalog
    # per customer and let each event pick among that customer's first N.
    features = np.array(FEATURES)
    shuffled = rng.permuted(np.tile(np.arange(len(features)), (n_customers, 1)), axis=1)
    feature_slot = (rng.uniform(0, 1, total) * feature_breadth[owner]).astype(int)
    feature_names = np.where(is_feature_use, features[shuffled[owner, feature_slot]], None)

    session_seconds = np.where(is_login, rng.exponential(300, total).astype(int), None)
    customer_ids = np.array([life.customer["customer_id"] for life in lifetimes])

    return pd.DataFrame({
        "event_id": uids(rng, total),
        "customer_id": customer_ids[owner],
        "timestamp": np.datetime_as_string(timestamps, unit="s"),
        "event_type": event_types,
        "feature_name": feature_names,
        "session_duration_sec": session_seconds,
        "metadata": None,
    })


CAMPAIGNS = [
    ("Q3 2024 Retention Push", "email", "At Risk", "2024-08-01", "2024-08-31"),
    ("Enterprise Onboarding Webinar", "webinar", "New Customers", "2024-09-15", "2024-09-15"),
    ("Holiday Discount 2024", "discount", "Hibernating", "2024-11-25", "2024-12-31"),
    ("New Year Kickoff", "email", "Loyal Customers", "2025-01-05", "2025-01-20"),
    ("Feature Launch Announcement", "in_app", "Champions", "2025-02-10", "2025-02-28"),
    ("Spring Re-engagement", "email", "At Risk", "2025-03-01", "2025-03-31"),
    ("Q2 Upsell Campaign", "email", "Loyal Customers", "2025-04-15", "2025-05-15"),
    ("Customer Success Check-in", "email", "Champions", "2025-05-01", "2025-05-31"),
    ("Mid-Year Review Webinar", "webinar", "New Customers", "2025-06-15", "2025-06-15"),
    ("Summer Promo", "discount", "Hibernating", "2025-07-01", "2025-07-31"),
    ("Back to Business", "email", "At Risk", "2025-09-01", "2025-09-30"),
    ("Product Update Blast", "in_app", "Champions", "2025-09-15", "2025-09-30"),
    ("Q4 Retention Sprint", "email", "At Risk", "2025-10-01", "2025-10-31"),
    ("Black Friday Deal", "discount", "Hibernating", "2025-11-24", "2025-11-30"),
    ("Year-End Review", "email", "Loyal Customers", "2025-12-01", "2025-12-15"),
    ("Referral Program Launch", "in_app", "Champions", "2024-10-01", "2024-10-31"),
    ("Startup Accelerator", "webinar", "New Customers", "2024-11-15", "2024-11-15"),
    ("API Workshop", "webinar", "Champions", "2025-01-20", "2025-01-20"),
    ("Win-Back Campaign", "email", "Hibernating", "2025-03-15", "2025-04-15"),
    ("Enterprise Expansion", "email", "Loyal Customers", "2025-04-01", "2025-04-30"),
    ("Health Check Outreach", "email", "At Risk", "2025-06-01", "2025-06-30"),
    ("New Feature Beta", "in_app", "Champions", "2025-07-15", "2025-08-15"),
    ("Training Series", "webinar", "New Customers", "2025-08-01", "2025-08-31"),
    ("Loyalty Rewards", "in_app", "Champions", "2025-10-15", "2025-11-15"),
    ("End of Year Renewal Push", "email", "At Risk", "2025-12-01", "2025-12-31"),
]


def generate_campaigns(rng: np.random.Generator) -> pd.DataFrame:
    """A fixed campaign calendar with randomized reach and conversion."""
    rows = []
    for name, campaign_type, segment, start, end in CAMPAIGNS:
        targeted = int(rng.uniform(200, 1200))
        conversion = float(rng.uniform(0.03, 0.25))
        rows.append({
            "campaign_id": uid(rng),
            "name": name,
            "type": campaign_type,
            "start_date": start,
            "end_date": end,
            "target_segment": segment,
            "customers_targeted": targeted,
            "customers_engaged": int(targeted * conversion),
            "conversion_rate": round(conversion, 4),
        })
    return pd.DataFrame(rows)
