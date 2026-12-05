"""Customer profiles and their subscriptions."""

from datetime import datetime, timedelta

import numpy as np
import pandas as pd
from faker import Faker

from app.services.data_generation.definitions import (
    CHANNEL_WEIGHTS,
    CHANNELS,
    CHURN_RATE,
    COMPANY_SIZE_WEIGHTS,
    COMPANY_SIZES,
    DATE_FORMAT,
    END_DATE,
    INDUSTRIES,
    MRR_BY_TIER,
    NUM_CUSTOMERS,
    PLAN_TIERS,
    REGION_WEIGHTS,
    REGIONS,
    START_DATE,
    uid,
)

# Plan-tier mix (free, starter, professional, enterprise) by company size:
# enterprises skew to the top tier, startups to free and starter.
PLAN_WEIGHTS_BY_SIZE = {
    "enterprise": [0.02, 0.08, 0.30, 0.60],
    "mid_market": [0.05, 0.15, 0.50, 0.30],
    "smb": [0.10, 0.40, 0.35, 0.15],
    "startup": [0.25, 0.40, 0.25, 0.10],
}
PAYMENT_METHODS = ["credit_card", "invoice", "ach"]
PAYMENT_METHOD_WEIGHTS = [0.60, 0.25, 0.15]
# (off, on) weights for auto-renewal. Customers on their way out switch it off
# more often, but not always: when every churned customer had it off, the
# churn model read the label from this column instead of learning behavior.
AUTO_RENEW_WEIGHTS = {True: [0.6, 0.4], False: [0.1, 0.9]}


def generate_customers(
    rng: np.random.Generator,
    fake: Faker,
    customer_count: int = NUM_CUSTOMERS,
    churn_rate: float = CHURN_RATE,
    primary_industry: str | None = None,
) -> pd.DataFrame:
    """Generate customers with demographic attributes.

    `churn_rate` is an upper bound: a selected customer whose churn date would
    fall after the data window stays active.
    """
    # Industry distribution — weight toward primary if specified
    if primary_industry and primary_industry in INDUSTRIES:
        n = len(INDUSTRIES)
        base_w = 0.5 / (n - 1)
        industry_weights = [base_w] * n
        industry_weights[INDUSTRIES.index(primary_industry)] = 0.5
    else:
        industry_weights = None

    rows = []
    for _ in range(customer_count):
        signup = START_DATE + timedelta(
            days=int(rng.exponential(scale=120))  # heavier early signups
        )
        signup = min(signup, END_DATE - timedelta(days=30))

        company_size = rng.choice(COMPANY_SIZES, p=COMPANY_SIZE_WEIGHTS)
        plan_tier = rng.choice(PLAN_TIERS, p=PLAN_WEIGHTS_BY_SIZE[company_size])

        rows.append({
            "customer_id": uid(rng),
            "name": fake.name(),
            "email": fake.email(),
            "company": fake.company(),
            "industry": rng.choice(INDUSTRIES, p=industry_weights),
            "company_size": company_size,
            "plan_tier": plan_tier,
            "signup_date": signup.strftime(DATE_FORMAT),
            "region": rng.choice(REGIONS, p=REGION_WEIGHTS),
            "acquisition_channel": rng.choice(CHANNELS, p=CHANNEL_WEIGHTS),
            "is_churned": 0,
            "churned_date": None,
        })

    df = pd.DataFrame(rows)

    churn_indices = rng.choice(
        len(df), size=int(customer_count * churn_rate), replace=False
    )
    for idx in churn_indices:
        signup = datetime.strptime(df.at[idx, "signup_date"], DATE_FORMAT)
        # Churn happens 60-300 days after signup
        days_to_churn = int(rng.uniform(60, 300))
        churn_date = signup + timedelta(days=days_to_churn)
        if churn_date <= END_DATE:
            df.at[idx, "is_churned"] = 1
            df.at[idx, "churned_date"] = churn_date.strftime(DATE_FORMAT)

    return df


def generate_subscriptions(
    customers: pd.DataFrame, rng: np.random.Generator
) -> pd.DataFrame:
    """One subscription per customer, priced around the plan tier's list MRR."""
    rows = []
    for c in customers.to_dict("records"):
        tier = c["plan_tier"]
        mrr = MRR_BY_TIER[tier] * rng.uniform(0.9, 1.1)
        signup = datetime.strptime(c["signup_date"], DATE_FORMAT)
        renewal = min(signup + timedelta(days=365), END_DATE)

        is_churned = bool(c["is_churned"])
        payment_failures = int(rng.poisson(0.5 if is_churned else 0.1))

        rows.append({
            "subscription_id": uid(rng),
            "customer_id": c["customer_id"],
            "plan_tier": tier,
            "mrr": round(mrr, 2),
            "start_date": signup.strftime(DATE_FORMAT),
            "renewal_date": renewal.strftime(DATE_FORMAT),
            "payment_method": rng.choice(PAYMENT_METHODS, p=PAYMENT_METHOD_WEIGHTS),
            "payment_failures_90d": payment_failures,
            "auto_renew": int(rng.choice([0, 1], p=AUTO_RENEW_WEIGHTS[is_churned])),
        })
    return pd.DataFrame(rows)
