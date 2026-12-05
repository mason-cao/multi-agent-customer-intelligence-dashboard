import { useQuery, useMutation } from '@tanstack/react-query';
import api from './client';
import { useWorkspaceCredentials, useWorkspaceQuery } from './workspaceQueries';
import type {
  OverviewKpis,
  OverviewNarrative,
  OverviewTrends,
  SegmentSummary,
  ChurnDistribution,
  AtRiskCustomer,
  FeatureImportance,
  ChurnModelCard,
  RecommendationSummary,
  RecommendationItem,
  SentimentSummary,
  AgentsSummary,
  CustomerListResponse,
  CustomerDetail,
  QueryResult,
  QuerySuggestion,
} from '../types';

const HEALTH_POLL_MS = 30_000;
const HEALTH_RETRY_DELAY_MS = 2_000;

/** Polls backend reachability; drives the status indicators in the shell. */
export function useHealthCheck() {
  return useQuery({
    queryKey: ['health'],
    queryFn: ({ signal }) => api.get<{ status: string }>('/health', { signal }),
    refetchInterval: HEALTH_POLL_MS,
    staleTime: HEALTH_POLL_MS,
    // The default 'online' mode pauses the poll when the browser is offline,
    // which would leave the last success on screen; let the fetch fail instead.
    networkMode: 'always',
    // One quick retry so a single dropped request doesn't flag the API as down.
    retry: 1,
    retryDelay: HEALTH_RETRY_DELAY_MS,
  });
}

export function useOverviewKpis() {
  return useWorkspaceQuery<OverviewKpis>('/overview/kpis', ['overview', 'kpis']);
}

export function useOverviewNarrative() {
  return useWorkspaceQuery<OverviewNarrative>('/overview/narrative', ['overview', 'narrative']);
}

export function useOverviewTrends() {
  return useWorkspaceQuery<OverviewTrends>('/overview/trends', ['overview', 'trends']);
}

export function useSegmentSummary() {
  return useWorkspaceQuery<SegmentSummary[]>('/segments/summary', ['segments', 'summary']);
}

export function useChurnDistribution() {
  return useWorkspaceQuery<ChurnDistribution[]>('/churn/distribution', ['churn', 'distribution']);
}

export function useAtRiskCustomers(limit = 20) {
  return useWorkspaceQuery<AtRiskCustomer[]>(`/churn/at-risk?limit=${limit}`, ['churn', 'at-risk', limit]);
}

export function useFeatureImportance() {
  return useWorkspaceQuery<FeatureImportance[]>('/churn/feature-importance', ['churn', 'feature-importance']);
}

export function useChurnModel() {
  return useWorkspaceQuery<ChurnModelCard>('/churn/model', ['churn', 'model']);
}

export function useRecommendationSummary() {
  return useWorkspaceQuery<RecommendationSummary>('/recommendations/summary', ['recommendations', 'summary']);
}

export function useTopRecommendations(limit = 20) {
  return useWorkspaceQuery<RecommendationItem[]>(`/recommendations/top?limit=${limit}`, ['recommendations', 'top', limit]);
}

export function useSentimentSummary() {
  return useWorkspaceQuery<SentimentSummary>('/sentiment/summary', ['sentiment', 'summary']);
}

export function useAgentsSummary() {
  return useWorkspaceQuery<AgentsSummary>('/agents/summary', ['agents', 'summary']);
}

export function useCustomers(limit = 50, offset = 0, q = '') {
  const search = q.trim();
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  if (search) params.set('q', search);
  return useWorkspaceQuery<CustomerListResponse>(
    `/customers?${params}`, ['customers', limit, offset, search], true,
  );
}

export function useCustomerDetail(customerId: string | null) {
  return useWorkspaceQuery<CustomerDetail>(
    `/customers/${encodeURIComponent(customerId ?? '')}`, ['customer', customerId], false, !!customerId,
  );
}

export function useAskQuestion() {
  const workspace = useWorkspaceCredentials();
  return useMutation<QueryResult, Error, string>({
    mutationFn: (question) => api.post<QueryResult>('/query', { question }, { workspace }),
  });
}

export function useQuerySuggestions() {
  // Suggestions come from the static intent registry, so they don't depend on
  // the active workspace and can be cached for the session.
  return useQuery<QuerySuggestion[]>({
    queryKey: ['query', 'suggestions'],
    queryFn: ({ signal }) => api.get<QuerySuggestion[]>('/query/suggestions', { signal }),
    staleTime: Infinity,
  });
}
