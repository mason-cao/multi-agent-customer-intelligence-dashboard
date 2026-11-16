/** Shimmering placeholder block; size it with utility classes. */
export default function Skeleton({ className = '' }: { className?: string }) {
  return <div className={`rounded-md shimmer ${className}`} />;
}
