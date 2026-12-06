from typing import Dict, List, Optional

from pydantic import BaseModel


class ChurnDistribution(BaseModel):
    risk_tier: str
    count: int
    mrr_at_risk: float


class AtRiskCustomer(BaseModel):
    customer_id: str
    name: str
    company: str
    churn_probability: float
    risk_tier: str
    top_risk_factor: str
    mrr: float


class FeatureImportance(BaseModel):
    feature: str
    importance: float


class ChurnModelCard(BaseModel):
    """What the latest churn model is and how well it separates churners."""

    available: bool
    scoring_version: Optional[str] = None
    model_type: Optional[str] = None
    prediction_horizon_days: Optional[int] = None
    roc_auc: Optional[float] = None
    avg_churn_probability: Optional[float] = None
    # Share of past monthly snapshots followed by churn within the horizon;
    # risk tiers are multiples of it.
    historical_churn_rate: Optional[float] = None
    # Lowest churn probability in each tier above Low.
    tier_thresholds: Dict[str, float] = {}
    training_snapshots: Optional[int] = None
    training_churned: Optional[int] = None
    customers_scored: Optional[int] = None
    top_features: List[FeatureImportance] = []
    trained_at: Optional[str] = None
