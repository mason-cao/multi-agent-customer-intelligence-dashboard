import { Cpu } from 'lucide-react';
import ChartCard from '../shared/ChartCard';
import Skeleton from '../shared/Skeleton';
import { useChurnModel } from '../../api/hooks';
import { formatNumber, formatPercent } from '../../utils/formatters';

function Stat({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div>
      <p className="text-[11px] font-semibold uppercase tracking-wide text-[var(--color-text-tertiary)]">
        {label}
      </p>
      <p className="mt-1 font-mono text-lg font-semibold text-white">{value}</p>
      {hint && <p className="mt-0.5 text-xs text-[var(--color-text-tertiary)]">{hint}</p>}
    </div>
  );
}

/** How the churn scores were produced, so they can be judged, not just read. */
export default function ModelCard({ className = '' }: { className?: string }) {
  const { data: model, isLoading, isError } = useChurnModel();

  return (
    <ChartCard
      title="Churn Model"
      description="Trained on monthly snapshots of each customer, using only what was known at the time"
      icon={Cpu}
      className={className}
    >
      {isLoading ? (
        <Skeleton className="h-24 w-full" />
      ) : isError ? (
        <p className="py-6 text-center text-sm text-[var(--color-danger)]">
          Couldn&apos;t load the model details.
        </p>
      ) : !model?.available ? (
        <p className="py-6 text-center text-sm text-[var(--color-text-tertiary)]">
          This workspace was set up before model details were recorded. Regenerate it to see them.
        </p>
      ) : (
        <div className="grid grid-cols-2 gap-5 sm:grid-cols-3 xl:grid-cols-6">
          <Stat
            label="Predicts"
            value={`${model.prediction_horizon_days ?? '?'} days`}
            hint="churn within this window"
          />
          <Stat
            label="ROC-AUC"
            value={model.roc_auc != null ? model.roc_auc.toFixed(3) : '—'}
            hint="out-of-fold, by customer"
          />
          <Stat
            label="Training rows"
            value={model.training_snapshots != null ? formatNumber(model.training_snapshots) : '—'}
            hint={
              model.training_churned != null
                ? `${formatNumber(model.training_churned)} followed by churn`
                : undefined
            }
          />
          <Stat
            label="Scored"
            value={model.customers_scored != null ? formatNumber(model.customers_scored) : '—'}
            hint="active customers"
          />
          <Stat
            label="Avg 30-day risk"
            value={model.avg_churn_probability != null ? formatPercent(model.avg_churn_probability) : '—'}
            hint={
              model.historical_churn_rate != null
                ? `usual rate ${formatPercent(model.historical_churn_rate)}`
                : undefined
            }
          />
          <Stat
            label="Trained"
            value={model.trained_at ? new Date(model.trained_at).toLocaleDateString() : '—'}
            hint={model.scoring_version ?? undefined}
          />
        </div>
      )}
    </ChartCard>
  );
}
