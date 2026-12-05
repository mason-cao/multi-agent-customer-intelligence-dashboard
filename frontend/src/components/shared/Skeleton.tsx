import type { CSSProperties } from 'react';

/** Shimmering placeholder block; size it with utility classes, or `style` for computed sizes. */
export default function Skeleton({ className = '', style }: { className?: string; style?: CSSProperties }) {
  return <div className={`rounded-md shimmer ${className}`} style={style} />;
}
