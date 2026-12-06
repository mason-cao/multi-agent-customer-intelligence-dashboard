import { useEffect } from 'react';
import { ArrowDownRight, ArrowUpRight, Target, TrendingDown, X } from 'lucide-react';
import Badge from '../shared/Badge';
import Skeleton from '../shared/Skeleton';
import { useCustomerDetail } from '../../api/hooks';
import { PALETTE, RISK_COLORS } from '../../utils/colors';
import { formatCurrency, formatPercent, humanize } from '../../utils/formatters';
import type { CustomerFeatureDetail } from '../../types';

const SIGNALS: { key: keyof CustomerFeatureDetail; label: string; format: (value: number) => string }[] = [
  { key: 'engagement_score', label: 'Engagement', format: (v) => v.toFixed(2) },
  { key: 'total_revenue', label: 'Revenue', format: formatCurrency },
  { key: 'tenure_days', label: 'Tenure', format: (v) => `${v}d` },
  { key: 'days_since_last_order', label: 'Since last order', format: (v) => `${v}d` },
  { key: 'login_frequency_30d', label: 'Logins (30d)', format: (v) => String(v) },
  { key: 'support_ticket_count_30d', label: 'Tickets (30d)', format: (v) => String(v) },
  { key: 'avg_sentiment', label: 'Sentiment', format: (v) => v.toFixed(2) },
  { key: 'nps_score', label: 'NPS', format: (v) => String(v) },
];

function Section({ title, icon: Icon, children }: {
  title: string;
  icon?: typeof Target;
  children: React.ReactNode;
}) {
  return (
    <section className="border-t border-white/[0.06] pt-4">
      <h3 className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-[var(--color-text-tertiary)]">
        {Icon && <Icon className="h-3.5 w-3.5 text-[var(--color-primary-400)]" />}
        {title}
      </h3>
      <div className="mt-3">{children}</div>
    </section>
  );
}

/** Slide-over explaining one customer: why their segment, score, and action. */
export default function CustomerDetailPanel({
  customerId,
  onClose,
}: {
  customerId: string;
  onClose: () => void;
}) {
  const { data, isLoading, isError } = useCustomerDetail(customerId);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  return (
    <div className="fixed inset-0 z-50 flex justify-end" role="dialog" aria-modal="true" aria-label="Customer details">
      <button
        type="button"
        aria-label="Close customer details"
        className="absolute inset-0 bg-black/50 backdrop-blur-sm"
        onClick={onClose}
      />
      <aside className="glass-elevated relative h-full w-full max-w-md overflow-y-auto p-6 animate-fade-in-up">
        <button
          type="button"
          onClick={onClose}
          className="absolute right-4 top-4 rounded-md p-1 text-[var(--color-text-tertiary)] transition hover:bg-white/10 hover:text-white"
          aria-label="Close"
        >
          <X className="h-4 w-4" />
        </button>

        {isLoading ? (
          <div className="space-y-3 pt-6">
            <Skeleton className="h-6 w-2/3" />
            <Skeleton className="h-24 w-full" />
            <Skeleton className="h-24 w-full" />
          </div>
        ) : isError || !data ? (
          <p className="pt-8 text-sm text-[var(--color-danger)]">Couldn&apos;t load this customer.</p>
        ) : (
          <div className="space-y-5">
            <header className="pr-8">
              <h2 className="text-xl font-bold text-white">{data.customer.name}</h2>
              <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
                {data.customer.company} &middot; {data.customer.industry}
              </p>
              <p className="mt-1 text-xs text-[var(--color-text-tertiary)]">
                {humanize(data.customer.plan_tier)} plan &middot; {humanize(data.customer.region)} &middot;
                {' '}signed up {data.customer.signup_date}
              </p>
            </header>

            <Section title="Churn risk" icon={TrendingDown}>
              {data.churn ? (
                <>
                  <div className="flex items-center gap-3">
                    <span className="font-mono text-2xl font-bold text-white">
                      {formatPercent(data.churn.probability)}
                    </span>
                    <Badge
                      color={RISK_COLORS[data.churn.risk_tier.toLowerCase()] ?? PALETTE.muted}
                      label={data.churn.risk_tier}
                      size="md"
                    />
                    <span className="text-xs text-[var(--color-text-tertiary)]">chance of churning in 30 days</span>
                  </div>
                  {data.churn.explanation && (
                    <p className="mt-3 text-sm leading-relaxed text-[var(--color-text-secondary)]">
                      {data.churn.explanation}
                    </p>
                  )}
                  <ul className="mt-3 space-y-1.5">
                    {data.churn.factors.map((factor) => {
                      const raises = factor.direction === 'increases risk';
                      const Arrow = raises ? ArrowUpRight : ArrowDownRight;
                      return (
                        <li key={factor.feature} className="flex items-center gap-2 text-sm">
                          <Arrow
                            className="h-4 w-4 shrink-0"
                            style={{ color: raises ? PALETTE.danger : PALETTE.success }}
                          />
                          <span className="text-white">{factor.descriptor}</span>
                          <span className="text-xs text-[var(--color-text-tertiary)]">{factor.direction}</span>
                        </li>
                      );
                    })}
                  </ul>
                </>
              ) : (
                <p className="text-sm text-[var(--color-text-secondary)]">
                  {data.customer.is_churned
                    ? `Churned${data.customer.churned_date ? ` on ${data.customer.churned_date}` : ''}. Churn risk is scored only for customers who can still leave.`
                    : 'No churn score for this customer yet.'}
                </p>
              )}
            </Section>

            {data.recommendation && (
              <Section title="Recommended action" icon={Target}>
                <p className="font-semibold text-white">{data.recommendation.action_label}</p>
                <p className="mt-1 text-sm text-[var(--color-text-secondary)]">{data.recommendation.primary_driver}</p>
                <p className="mt-2 text-sm leading-relaxed text-[var(--color-text-tertiary)]">
                  {data.recommendation.reasoning}
                </p>
                <p className="mt-2 text-xs text-[var(--color-text-tertiary)]">
                  {/* Monitor-only actions carry placeholder owner and channel values. */}
                  {data.recommendation.recommended_owner.toLowerCase() === 'none'
                    ? 'No outreach needed'
                    : `${data.recommendation.recommended_owner} via ${humanize(data.recommendation.recommended_channel)}, ${humanize(data.recommendation.target_timeframe).toLowerCase()}`}
                  {' '}&middot; urgency {Math.round(data.recommendation.urgency_score)}/100
                </p>
              </Section>
            )}

            {data.segment && (
              <Section title="Segment">
                <p className="font-semibold text-white">{data.segment.name}</p>
                {data.segment.reason && (
                  <p className="mt-1 text-sm text-[var(--color-text-secondary)]">{data.segment.reason}</p>
                )}
              </Section>
            )}

            {data.features && (
              <Section title="Signals">
                <dl className="grid grid-cols-2 gap-x-4 gap-y-3">
                  {SIGNALS.map(({ key, label, format }) => {
                    const value = data.features?.[key];
                    return (
                      <div key={key}>
                        <dt className="text-xs text-[var(--color-text-tertiary)]">{label}</dt>
                        <dd className="font-mono text-sm text-white">{value != null ? format(value) : '—'}</dd>
                      </div>
                    );
                  })}
                </dl>
              </Section>
            )}
          </div>
        )}
      </aside>
    </div>
  );
}
