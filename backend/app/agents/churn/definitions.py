"""Churn configuration shared by computation and validation."""


SCORING_VERSION = "gb-v3-usual-rate-tiers"

# The model predicts churn within this many days. Training rows are monthly
# snapshots of every customer still active at each cutoff, labelled by whether
# they churned in the following horizon, so the model learns what churn looks
# like ahead of time instead of after it happened.
PREDICTION_HORIZON_DAYS = 30
# A snapshot needs some history behind it to describe a customer at all.
MIN_SNAPSHOT_TENURE_DAYS = 30
# Every churn snapshot is kept; retained snapshots are sampled down to this
# many per churn snapshot (but at least MIN_NEGATIVE_SAMPLES) to bound training
# time, and scores are corrected back for the sampling rate.
NEGATIVES_PER_POSITIVE = 10
MIN_NEGATIVE_SAMPLES = 2000

# Every feature is measured as of the snapshot. Engagement score and segment
# are left out: both are derived from end-of-window activity, so for a churned
# customer they describe the account after it had already gone quiet.
MODEL_FEATURES = [
    "login_frequency_7d",
    "login_frequency_30d",
    "feature_usage_breadth",
    "session_duration_avg",
    "total_revenue",
    "order_count",
    "days_since_last_order",
    "avg_order_value",
    "support_ticket_count_30d",
    "avg_sentiment",
    "nps_score",
    "tenure_days",
    "mrr",
    "payment_failures_90d",
    "auto_renew",
]

# Value for a snapshot with no source rows behind a feature.
FEATURE_DEFAULTS = {
    "login_frequency_7d": 0,
    "login_frequency_30d": 0,
    "feature_usage_breadth": 0,
    "session_duration_avg": 0.0,
    "total_revenue": 0.0,
    "order_count": 0,
    "days_since_last_order": 999,
    "avg_order_value": 0.0,
    "support_ticket_count_30d": 0,
    "avg_sentiment": 0.0,  # neutral
    "nps_score": 5.0,  # mid-scale
    "tenure_days": 0,
    "mrr": 0.0,
    "payment_failures_90d": 0,
    "auto_renew": 1,
}

FEATURE_DISPLAY_NAMES = {
    "login_frequency_7d": "recent login activity",
    "login_frequency_30d": "login frequency",
    "feature_usage_breadth": "feature adoption breadth",
    "session_duration_avg": "session duration",
    "total_revenue": "total revenue",
    "order_count": "purchase frequency",
    "days_since_last_order": "purchase recency",
    "avg_order_value": "average order value",
    "support_ticket_count_30d": "support ticket volume",
    "avg_sentiment": "customer sentiment",
    "nps_score": "NPS score",
    "tenure_days": "customer tenure",
    "mrr": "monthly recurring revenue",
    "payment_failures_90d": "payment failures",
    "auto_renew": "auto-renewal status",
}

RISK_DESCRIPTORS = {
    "login_frequency_7d": ("low recent login activity", "active recent logins"),
    "login_frequency_30d": ("declining login frequency", "consistent login activity"),
    "feature_usage_breadth": ("narrow feature adoption", "broad feature usage"),
    "session_duration_avg": ("short session durations", "healthy session engagement"),
    "total_revenue": ("low revenue contribution", "significant revenue history"),
    "order_count": ("low purchase frequency", "active purchasing"),
    "days_since_last_order": ("long time since last purchase", "recent purchase activity"),
    "avg_order_value": ("low order values", "healthy order values"),
    "support_ticket_count_30d": ("high support ticket volume", "low support needs"),
    "avg_sentiment": ("negative sentiment", "positive sentiment"),
    "nps_score": ("low NPS rating", "high NPS rating"),
    "tenure_days": ("early in the customer lifecycle", "established relationship"),
    "mrr": ("low monthly revenue", "healthy monthly revenue"),
    "payment_failures_90d": ("recent payment failures", "clean payment history"),
    "auto_renew": ("auto-renewal disabled", "auto-renewal active"),
}

# Risk tiers compare a customer's 30-day churn probability with the workspace's
# usual 30-day churn rate, measured over its own history. A tier means the same
# thing in every workspace, and when risk rises, more customers reach Critical.
TIER_RISK_MULTIPLES = [
    (4.0, "Critical"),  # four times the usual rate or more
    (2.0, "High"),
    (1.0, "Medium"),    # at or above the usual rate
    (0.0, "Low"),       # below the usual rate
]

MODEL_PARAMS = {
    "n_estimators": 100,
    "max_depth": 4,
    "learning_rate": 0.1,
    "min_samples_leaf": 20,
    "subsample": 0.8,
    "random_state": 42,
}

CV_FOLDS = 5
# Out-of-fold ROC-AUC below this means the model barely separates customers
# who went on to churn from those who stayed.
MIN_ROC_AUC = 0.70
