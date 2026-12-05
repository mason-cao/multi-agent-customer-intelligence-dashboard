import { useEffect, useState } from 'react';
import { Users, ChevronLeft, ChevronRight, Search } from 'lucide-react';
import PageHeader from '../components/shared/PageHeader';
import Card from '../components/shared/Card';
import EmptyState from '../components/shared/EmptyState';
import ErrorCard from '../components/shared/ErrorCard';
import Skeleton from '../components/shared/Skeleton';
import { useCustomers } from '../api/hooks';
import Badge from '../components/shared/Badge';
import { SEGMENT_COLORS, RISK_COLORS, PALETTE } from '../utils/colors';
import { formatCurrency } from '../utils/formatters';
import CustomerDetailPanel from '../components/customers/CustomerDetailPanel';

const PAGE_SIZE = 25;
const SEARCH_DEBOUNCE_MS = 300;

export default function Customer360() {
  const [page, setPage] = useState(0);
  const [searchInput, setSearchInput] = useState('');
  const [search, setSearch] = useState('');
  const [selectedId, setSelectedId] = useState<string | null>(null);

  // Debounce typing, and reset to page 1 whenever the filter changes.
  useEffect(() => {
    const timer = setTimeout(() => {
      setSearch(searchInput);
      setPage(0);
    }, SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [searchInput]);

  const offset = page * PAGE_SIZE;
  const { data, isLoading, isError } = useCustomers(PAGE_SIZE, offset, search);

  const totalPages = data ? Math.ceil(data.total / PAGE_SIZE) : 0;
  const isFiltering = search.trim().length > 0;

  return (
    <div>
      <PageHeader
        title="Customer 360 Explorer"
        description="Browse enriched customer profiles. Select one to see why it was scored and segmented as it was."
      />

      {isLoading ? (
        <Card>
          <div className="space-y-3">
            {Array.from({ length: 10 }).map((_, i) => (
              <Skeleton key={i} className="h-8 w-full" />
            ))}
          </div>
        </Card>
      ) : isError || !data ? (
        <ErrorCard message="Failed to load customer data." />
      ) : data.customers.length === 0 && !isFiltering ? (
        <EmptyState
          icon={Users}
          title="No customer profiles found"
          description="Customer profiles will appear here once the intelligence pipeline has processed this workspace's data."
        />
      ) : (
        <>
          {/* Summary bar */}
          <Card className="mb-6">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex items-center gap-2">
                <Users className="h-4 w-4 text-[var(--color-primary-400)]" />
                <span className="text-sm font-semibold text-white">
                  {data.total.toLocaleString()} {isFiltering ? 'matching customers' : 'customers'}
                </span>
              </div>
              <div className="relative min-w-0 flex-1 sm:max-w-xs">
                <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[var(--color-text-tertiary)]" />
                <input
                  type="search"
                  value={searchInput}
                  onChange={(e) => setSearchInput(e.target.value)}
                  placeholder="Search name, company, or email…"
                  aria-label="Search customers"
                  className="glass-input w-full py-2 pl-9 pr-3 text-sm"
                />
              </div>
              <div className="flex items-center gap-3">
                <button
                  type="button"
                  aria-label="Previous customer page"
                  onClick={() => setPage(Math.max(0, page - 1))}
                  disabled={page === 0}
                  className="rounded-lg border border-white/15 p-1.5 text-[var(--color-text-secondary)] transition hover:bg-white/[0.08] hover:text-white/80 disabled:opacity-30"
                >
                  <ChevronLeft className="h-4 w-4" />
                </button>
                <span className="rounded-md bg-white/5 px-2.5 py-1 font-mono text-xs text-[var(--color-text-secondary)]">
                  Page {page + 1} of {Math.max(totalPages, 1)}
                </span>
                <button
                  type="button"
                  aria-label="Next customer page"
                  onClick={() => setPage(Math.min(totalPages - 1, page + 1))}
                  disabled={page >= totalPages - 1}
                  className="rounded-lg border border-white/15 p-1.5 text-[var(--color-text-secondary)] transition hover:bg-white/[0.08] hover:text-white/80 disabled:opacity-30"
                >
                  <ChevronRight className="h-4 w-4" />
                </button>
              </div>
            </div>
          </Card>

          {/* Customer table */}
          <Card>
            <div className="overflow-x-auto">
              <table className="metric-table min-w-[920px] text-left text-sm">
                <thead>
                  <tr>
                    <th className="pb-2 font-medium">Name</th>
                    <th className="pb-2 font-medium">Company</th>
                    <th className="pb-2 font-medium">Plan</th>
                    <th className="pb-2 font-medium">Segment</th>
                    <th className="pb-2 font-medium text-right">Revenue</th>
                    <th className="pb-2 font-medium text-right">Engagement</th>
                    <th className="pb-2 font-medium text-right">Churn %</th>
                    <th className="pb-2 font-medium">Risk</th>
                    <th className="pb-2 font-medium text-right">Sentiment</th>
                  </tr>
                </thead>
                <tbody>
                  {data.customers.length === 0 && (
                    <tr>
                      <td colSpan={9} className="py-10 text-center text-sm text-[var(--color-text-tertiary)]">
                        No customers match “{search.trim()}”.
                      </td>
                    </tr>
                  )}
                  {data.customers.map((c) => (
                    <tr
                      key={c.customer_id}
                      onClick={() => setSelectedId(c.customer_id)}
                      onKeyDown={(event) => {
                        if (event.key === 'Enter') setSelectedId(c.customer_id);
                      }}
                      tabIndex={0}
                      aria-label={`Show details for ${c.name}`}
                      className="cursor-pointer border-b border-white/[0.06] last:border-0 transition-colors hover:bg-white/5 focus:bg-white/5 focus:outline-none"
                    >
                      <td className="py-2.5 font-medium text-white">
                        {c.name}
                      </td>
                      <td className="py-2.5 text-[var(--color-text-secondary)]">
                        {c.company}
                      </td>
                      <td className="py-2.5">
                        <span className="rounded-full bg-white/10 px-2 py-0.5 text-[10px] font-semibold uppercase text-[var(--color-text-secondary)]">
                          {c.plan_tier}
                        </span>
                      </td>
                      <td className="py-2.5">
                        {c.segment_name ? (
                          <span className="inline-flex items-center gap-2 text-xs">
                            <span
                              className="h-2 w-2 rounded-full"
                              style={{
                                backgroundColor:
                                  SEGMENT_COLORS[c.segment_name] ?? PALETTE.muted,
                              }}
                            />
                            <span
                              style={{
                                color:
                                  SEGMENT_COLORS[c.segment_name] ??
                                  'var(--color-text-secondary)',
                              }}
                            >
                              {c.segment_name}
                            </span>
                          </span>
                        ) : (
                          <span className="text-xs text-[var(--color-text-tertiary)]">
                            —
                          </span>
                        )}
                      </td>
                      <td className="py-2.5 text-right font-mono text-[var(--color-text-secondary)]">
                        {c.total_revenue != null
                          ? formatCurrency(c.total_revenue)
                          : '—'}
                      </td>
                      <td className="py-2.5 text-right font-mono text-[var(--color-text-secondary)]">
                        {c.engagement_score != null
                          ? c.engagement_score.toFixed(2)
                          : '—'}
                      </td>
                      <td className="py-2.5 text-right font-mono text-[var(--color-text-secondary)]">
                        {c.churn_probability != null
                          ? `${(c.churn_probability * 100).toFixed(1)}%`
                          : '—'}
                      </td>
                      <td className="py-2.5">
                        {c.risk_tier ? (
                          <Badge
                            color={RISK_COLORS[c.risk_tier.toLowerCase()] ?? PALETTE.muted}
                            label={c.risk_tier}
                            size="md"
                            className="min-w-14 justify-center capitalize"
                          />
                        ) : c.is_churned ? (
                          // Churn risk is scored only for customers who can still leave.
                          <Badge
                            color={PALETTE.muted}
                            label="Churned"
                            size="md"
                            className="min-w-14 justify-center"
                          />
                        ) : (
                          <span className="text-xs text-[var(--color-text-tertiary)]">
                            —
                          </span>
                        )}
                      </td>
                      <td className="py-2.5 text-right">
                        {c.avg_sentiment != null ? (
                          <span
                            className="font-mono font-semibold"
                            style={{
                              color:
                                c.avg_sentiment > 0.2
                                  ? PALETTE.success
                                  : c.avg_sentiment > -0.2
                                    ? 'var(--color-text-tertiary)'
                                    : PALETTE.danger,
                            }}
                          >
                            {c.avg_sentiment.toFixed(2)}
                          </span>
                        ) : (
                          <span className="text-xs text-[var(--color-text-tertiary)]">
                            —
                          </span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>
        </>
      )}

      {selectedId && (
        <CustomerDetailPanel customerId={selectedId} onClose={() => setSelectedId(null)} />
      )}
    </div>
  );
}
