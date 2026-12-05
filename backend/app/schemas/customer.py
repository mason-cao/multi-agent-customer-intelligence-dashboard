from typing import Optional

from pydantic import BaseModel


class CustomerListItem(BaseModel):
    customer_id: str
    name: str
    email: str
    company: str
    industry: str
    plan_tier: str
    signup_date: str
    region: str
    is_churned: bool
    engagement_score: Optional[float] = None
    total_revenue: Optional[float] = None
    segment_name: Optional[str] = None
    churn_probability: Optional[float] = None
    risk_tier: Optional[str] = None
    avg_sentiment: Optional[float] = None


class CustomerListResponse(BaseModel):
    customers: list[CustomerListItem]
    total: int


class CustomerProfile(BaseModel):
    customer_id: str
    name: str
    email: str
    company: str
    industry: str
    company_size: str
    plan_tier: str
    signup_date: str
    region: str
    is_churned: bool
    churned_date: Optional[str] = None


class CustomerFeatureDetail(BaseModel):
    engagement_score: Optional[float] = None
    total_revenue: Optional[float] = None
    order_count: Optional[int] = None
    days_since_last_order: Optional[int] = None
    login_frequency_30d: Optional[int] = None
    support_ticket_count_30d: Optional[int] = None
    tenure_days: Optional[int] = None
    avg_sentiment: Optional[float] = None
    nps_score: Optional[float] = None


class CustomerSegmentDetail(BaseModel):
    name: str
    description: Optional[str] = None
    reason: Optional[str] = None


class RiskFactor(BaseModel):
    feature: str
    descriptor: str
    direction: str
    value: Optional[float] = None
    importance: Optional[float] = None


class CustomerChurnDetail(BaseModel):
    probability: float
    risk_tier: str
    explanation: Optional[str] = None
    factors: list[RiskFactor]


class CustomerRecommendationDetail(BaseModel):
    action_label: str
    action_category: str
    primary_driver: str
    reasoning: str
    urgency_score: float
    recommended_channel: str
    recommended_owner: str
    target_timeframe: str


class CustomerDetail(BaseModel):
    """One customer with the reasoning behind their segment, score, and action.

    `churn` and `recommendation` are absent for customers who already churned.
    """

    customer: CustomerProfile
    features: Optional[CustomerFeatureDetail] = None
    segment: Optional[CustomerSegmentDetail] = None
    churn: Optional[CustomerChurnDetail] = None
    recommendation: Optional[CustomerRecommendationDetail] = None
