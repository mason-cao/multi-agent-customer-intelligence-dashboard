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
