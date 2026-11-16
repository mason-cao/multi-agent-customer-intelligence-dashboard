from typing import List, Optional, Union

from pydantic import BaseModel


class KpiCard(BaseModel):
    label: str
    value: Union[str, float, int]
    # Signed change versus the prior period; 0 when the KPI has no trend and
    # trend_label is plain context.
    trend: float = 0.0
    trend_label: str


class OverviewKpis(BaseModel):
    total_customers: KpiCard
    monthly_revenue: KpiCard
    churn_risk: KpiCard
    avg_sentiment: KpiCard
    mrr_at_risk: KpiCard


class NarrativeMetric(BaseModel):
    label: str
    value: Union[str, float, int]


class NarrativeResponse(BaseModel):
    executive_summary: str
    key_metrics: List[NarrativeMetric]
    highlights: List[str]
    concerns: List[str]
    # When the NarrativeAgent wrote the summary; null for the fallback text.
    generated_at: Optional[str] = None


class TrendPoint(BaseModel):
    period: str
    value: float


class OverviewTrends(BaseModel):
    revenue: List[TrendPoint]
    customers: List[TrendPoint]
