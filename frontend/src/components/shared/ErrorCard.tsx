import { AlertTriangle } from 'lucide-react';
import Card from './Card';

/** Inline failure line, for a section that already sits inside a card. */
export function ErrorMessage({ message }: { message: string }) {
  return (
    <p role="alert" className="flex items-center gap-2 text-sm text-danger">
      <AlertTriangle className="h-4 w-4 shrink-0" />
      {message}
    </p>
  );
}

/** Inline failure notice for a page section whose data could not be loaded. */
export default function ErrorCard({ message }: { message: string }) {
  return (
    <Card className="border-danger/20 bg-danger/10">
      <ErrorMessage message={message} />
    </Card>
  );
}
