// Overview
export interface KpiData {
  label: string;
  value: string | number;
  /** Signed change vs. the prior period; 0 when the KPI has no trend. */
  trend: number;
  trend_label: string;
}

export interface OverviewKpis {
  total_customers: KpiData;
  monthly_revenue: KpiData;
  churn_risk: KpiData;
  avg_sentiment: KpiData;
  mrr_at_risk: KpiData;
}

export interface NarrativeMetric {
  label: string;
  value: string | number;
}

export interface OverviewNarrative {
  executive_summary: string;
  key_metrics: NarrativeMetric[];
  highlights: string[];
  concerns: string[];
  /** When the NarrativeAgent wrote the summary; null for the fallback text. */
  generated_at: string | null;
}

export interface TrendPoint {
  period: string;
  value: number;
}

export interface OverviewTrends {
  revenue: TrendPoint[];
  customers: TrendPoint[];
}

export interface AgentRun {
  id: string;
  agent_name: string;
  run_id: string;
  status: 'completed' | 'failed' | 'partial';
  started_at: string;
  completed_at: string | null;
  duration_ms: number | null;
  tokens_used: number | null;
  model_used: string | null;
}

// Segments
export interface SegmentSummary {
  segment_id: number;
  segment_name: string;
  customer_count: number;
  avg_revenue: number;
  avg_engagement: number;
  avg_churn_risk: number;
}

// Churn
export interface ChurnDistribution {
  risk_tier: string;
  count: number;
  mrr_at_risk: number;
}

export interface AtRiskCustomer {
  customer_id: string;
  name: string;
  company: string;
  churn_probability: number;
  risk_tier: string;
  top_risk_factor: string;
  mrr: number;
}

export interface FeatureImportance {
  feature: string;
  importance: number;
}

/** The latest churn model, as recorded by its agent run. */
export interface ChurnModelCard {
  available: boolean;
  scoring_version: string | null;
  model_type: string | null;
  prediction_horizon_days: number | null;
  roc_auc: number | null;
  avg_churn_probability: number | null;
  /** Share of past monthly snapshots followed by churn; risk tiers are multiples of it. */
  historical_churn_rate: number | null;
  /** Lowest 30-day churn probability in each tier above Low. */
  tier_thresholds: Record<string, number>;
  training_snapshots: number | null;
  training_churned: number | null;
  customers_scored: number | null;
  top_features: FeatureImportance[];
  trained_at: string | null;
}

// Recommendations
export interface RecommendationSummary {
  total_recommendations: number;
  action_distribution: Record<string, number>;
  category_distribution: Record<string, number>;
  priority_distribution: Record<string, number>;
  confidence_distribution: Record<string, number>;
  avg_urgency: number;
  timeframe_distribution: Record<string, number>;
}

export interface RecommendationItem {
  recommendation_id: string;
  customer_id: string;
  customer_name: string | null;
  company: string | null;
  action_code: string;
  action_label: string;
  action_category: string;
  action_priority: number;
  urgency_score: number;
  confidence: string;
  primary_driver: string;
  secondary_driver: string | null;
  reasoning: string;
  recommended_channel: string;
  recommended_owner: string;
  target_timeframe: string;
}

// Sentiment
export interface TopicSummary {
  topic: string;
  count: number;
  avg_sentiment: number;
}

export interface SentimentSummary {
  distribution: Record<string, number>;
  avg_score: number;
  total: number;
  topics: TopicSummary[];
}

// Agent Audit
export interface AuditCheck {
  audit_id: string;
  check_category: string;
  check_name: string;
  severity: string;
  passed: boolean;
  audit_message: string;
}

export interface AuditSummaryData {
  total_checks: number;
  passed: number;
  failed: number;
  critical_failures: number;
  warnings: number;
  check_categories: Record<string, { passed: number; total: number }>;
}

export interface AgentsSummary {
  audit: AuditSummaryData;
  runs: AgentRun[];
  checks: AuditCheck[];
}

// Customer list
export interface CustomerDetail {
  customer_id: string;
  name: string;
  email: string;
  company: string;
  industry: string;
  plan_tier: string;
  signup_date: string;
  region: string;
  is_churned: boolean;
  engagement_score: number | null;
  total_revenue: number | null;
  segment_name: string | null;
  churn_probability: number | null;
  risk_tier: string | null;
  avg_sentiment: number | null;
}

export interface CustomerListResponse {
  customers: CustomerDetail[];
  total: number;
}

// Query
export type QueryResultKind = 'metric' | 'list' | 'table' | 'distribution' | 'text';

export interface QueryResult {
  query_id: string;
  original_question: string;
  matched_intent: string;
  query_status: string;
  answer_text: string;
  structured_result: unknown | null;
  source_tables: string | null;
  row_count: number | null;
  execution_ms: number | null;
  query_version: string;
  executed_at: string;
  result_kind?: QueryResultKind | null;
  suggested_followups?: string[];
  /** The approved query template that answered, in words. */
  intent_description?: string | null;
  /** How the template was chosen; null when none was. */
  routed_by?: 'keywords' | 'llm' | null;
}

export interface QuerySuggestion {
  intent: string;
  label: string;
  example: string;
}

export interface CustomerProfile {
  customer_id: string;
  name: string;
  email: string;
  company: string;
  industry: string;
  company_size: string;
  plan_tier: string;
  signup_date: string;
  region: string;
  is_churned: boolean;
  churned_date: string | null;
}

export interface CustomerFeatureDetail {
  engagement_score: number | null;
  total_revenue: number | null;
  order_count: number | null;
  days_since_last_order: number | null;
  login_frequency_30d: number | null;
  support_ticket_count_30d: number | null;
  tenure_days: number | null;
  avg_sentiment: number | null;
  nps_score: number | null;
}

export interface RiskFactor {
  feature: string;
  descriptor: string;
  direction: string;
  value: number | null;
  importance: number | null;
}

/** One customer and the reasoning behind their segment, score, and action. */
export interface CustomerDetail {
  customer: CustomerProfile;
  features: CustomerFeatureDetail | null;
  segment: { name: string; description: string | null; reason: string | null } | null;
  /** Absent for customers who already churned. */
  churn: {
    probability: number;
    risk_tier: string;
    explanation: string | null;
    factors: RiskFactor[];
  } | null;
  recommendation: {
    action_label: string;
    action_category: string;
    primary_driver: string;
    reasoning: string;
    urgency_score: number;
    recommended_channel: string;
    recommended_owner: string;
    target_timeframe: string;
  } | null;
}
