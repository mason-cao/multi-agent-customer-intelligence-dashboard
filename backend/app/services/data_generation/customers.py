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
# Days from signup to churn: at least two months, with a long tail so churn
# continues after the first year. When churn stopped at 300 days, every
# established customer carried zero risk and risk tiers ranked ties.
MIN_DAYS_TO_CHURN = 60
CHURN_DELAY_SCALE_DAYS = 240


def generate_customers(
    rng: np.random.Generator,
    fake: Faker,
    customer_count: int = NUM_CUSTOMERS,
    churn_rate: float = CHURN_RATE,
    primary_industry: str | None = None,
) -> pd.DataFrame:
    """Generate customers with demographic attributes.

    `churn_rate` is the share of customers who churn inside the data window.
    Churn can come at any tenure past two months. Customers whose churn would
    fall after the window stay active with a `planned_churn_date`, which drives
    their fading activity; it is generator state and is not stored.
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

    # When each customer would churn if they were one who leaves.
    days_to_churn = MIN_DAYS_TO_CHURN + rng.exponential(CHURN_DELAY_SCALE_DAYS, len(df))
    planned = pd.to_datetime(df["signup_date"]) + pd.to_timedelta(days_to_churn.astype(int), unit="D")
    in_window = (planned <= END_DATE).to_numpy()

    target = int(customer_count * churn_rate)
    within = np.flatnonzero(in_window)
    churners = rng.choice(within, size=min(target, len(within)), replace=False)
    # Leavers whose date lands after the window are still active when it ends.
    # The delay distribution sets how many there are per churner observed.
    after = np.flatnonzero(~in_window)
    upcoming = rng.choice(
        after, size=min(len(after), round(target * len(after) / max(1, len(within)))),
        replace=False,
    )

    planned_dates = planned.dt.strftime(DATE_FORMAT)
    df["planned_churn_date"] = None
    df.loc[churners, "is_churned"] = 1
    df.loc[churners, "churned_date"] = planned_dates.loc[churners]
    df.loc[churners, "planned_churn_date"] = planned_dates.loc[churners]
    df.loc[upcoming, "planned_churn_date"] = planned_dates.loc[upcoming]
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

        # Customers on their way out, including those due after the window.
        leaving = bool(c["is_churned"]) or isinstance(c.get("planned_churn_date"), str)
        payment_failures = int(rng.poisson(0.5 if leaving else 0.1))

        rows.append({
            "subscription_id": uid(rng),
            "customer_id": c["customer_id"],
            "plan_tier": tier,
            "mrr": round(mrr, 2),
            "start_date": signup.strftime(DATE_FORMAT),
            "renewal_date": renewal.strftime(DATE_FORMAT),
            "payment_method": rng.choice(PAYMENT_METHODS, p=PAYMENT_METHOD_WEIGHTS),
            "payment_failures_90d": payment_failures,
            "auto_renew": int(rng.choice([0, 1], p=AUTO_RENEW_WEIGHTS[leaving])),
        })
    return pd.DataFrame(rows)
