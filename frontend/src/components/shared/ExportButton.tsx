import { useState } from 'react';
import { Download, Loader2 } from 'lucide-react';
import { downloadFile } from '../../api/client';
import { getApiErrorDetail } from '../../api/errors';

/** Downloads a CSV from the API with the current workspace credentials. */
export default function ExportButton({
  path,
  filename,
  label = 'Export CSV',
}: {
  path: string;
  filename: string;
  label?: string;
}) {
  const [isExporting, setIsExporting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleExport() {
    setIsExporting(true);
    setError(null);
    try {
      await downloadFile(path, filename);
    } catch (exportError) {
      setError(getApiErrorDetail(exportError) ?? 'Export failed. Try again.');
    } finally {
      setIsExporting(false);
    }
  }

  return (
    <div className="flex items-center gap-2">
      {error && <span className="text-xs text-[var(--color-danger)]">{error}</span>}
      <button
        type="button"
        onClick={handleExport}
        disabled={isExporting}
        className="btn-secondary px-3 py-1.5 text-xs disabled:cursor-not-allowed disabled:opacity-50"
      >
        {isExporting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Download className="h-3.5 w-3.5" />}
        {label}
      </button>
    </div>
  );
}
