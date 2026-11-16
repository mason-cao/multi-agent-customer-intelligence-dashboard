import { useHealthCheck } from '../../api/hooks';

const STATUS = {
  online: { label: 'API online', color: 'var(--color-success)' },
  offline: { label: 'API unreachable', color: 'var(--color-danger)' },
  checking: { label: 'Checking API…', color: 'var(--color-muted)' },
} as const;

/** Live backend reachability, from polling /api/health. */
export default function SystemStatus({ className = '' }: { className?: string }) {
  const { isSuccess, isError } = useHealthCheck();
  const state = isError ? 'offline' : isSuccess ? 'online' : 'checking';
  const { label, color } = STATUS[state];

  return (
    <div role="status" className={`flex items-center gap-2 ${className}`}>
      <span className="relative flex h-1.5 w-1.5">
        {state === 'online' && (
          <span
            className="absolute inline-flex h-full w-full animate-ping rounded-full opacity-50"
            style={{ backgroundColor: color }}
          />
        )}
        <span className="relative inline-flex h-1.5 w-1.5 rounded-full" style={{ backgroundColor: color }} />
      </span>
      <p className="text-[10px] font-medium text-[var(--color-text-tertiary)]">{label}</p>
    </div>
  );
}
