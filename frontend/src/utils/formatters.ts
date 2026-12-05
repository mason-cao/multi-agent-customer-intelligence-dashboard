export function formatCurrency(value: number): string {
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
    minimumFractionDigits: 0,
    maximumFractionDigits: 0,
  }).format(value);
}

export function formatNumber(value: number): string {
  return new Intl.NumberFormat('en-US').format(value);
}

export function formatPercent(value: number): string {
  return `${(value * 100).toFixed(1)}%`;
}

/**
 * Title-case a snake_case identifier: "this_week" → "This Week". Text that is
 * already a display label ("Re-engagement Campaign") is returned unchanged.
 */
export function humanize(value: string): string {
  const text = value.trim();
  if (/\s/.test(text)) return text;
  return text
    .replace(/_+/g, ' ')
    .trim()
    .replace(/(^|\s)\S/g, (char) => char.toUpperCase());
}
