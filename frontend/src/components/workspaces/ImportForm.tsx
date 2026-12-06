import { useId, useState } from 'react';
import type { FormEvent } from 'react';
import { AlertTriangle, ArrowRight, CheckCircle2, FileSpreadsheet, Info, Loader2, Upload } from 'lucide-react';
import { useImportSpec, useImportWorkspace } from '../../api/workspaces';
import { getApiErrorDetail, getApiErrorDetailList } from '../../api/errors';
import type { ImportProblem, ImportTableSpec, Workspace, WorkspaceImportResult } from '../../types/workspace';
import Skeleton from '../shared/Skeleton';

function FileField({
  spec,
  file,
  onChange,
}: {
  spec: ImportTableSpec;
  file: File | null;
  onChange: (file: File | null) => void;
}) {
  const inputId = useId();
  return (
    <div className="rounded-lg border border-white/[0.08] p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <label htmlFor={inputId} className="flex items-center gap-2 text-sm font-semibold text-white">
            <FileSpreadsheet className="h-4 w-4 text-[var(--color-primary-400)]" />
            {spec.file}
            <span className="text-xs font-normal text-[var(--color-text-tertiary)]">
              {spec.required ? 'required' : 'optional'}
            </span>
          </label>
          <p className="mt-1 text-xs text-[var(--color-text-tertiary)]">{spec.description}</p>
        </div>
        <input
          id={inputId}
          type="file"
          accept=".csv,text/csv"
          onChange={(event) => onChange(event.target.files?.[0] ?? null)}
          className="max-w-[16rem] text-xs text-[var(--color-text-secondary)] file:mr-3 file:rounded-md file:border-0 file:bg-white/10 file:px-3 file:py-1.5 file:text-xs file:text-white hover:file:bg-white/15"
        />
      </div>
      <details className="mt-2 text-xs text-[var(--color-text-tertiary)]">
        <summary className="cursor-pointer select-none">Columns</summary>
        <ul className="mt-2 grid grid-cols-1 gap-1 sm:grid-cols-2">
          {spec.columns.map((column) => (
            <li key={column.name}>
              <span className={`font-mono ${column.required ? 'text-white' : ''}`}>{column.name}</span>
              <span> · {column.type}{column.required ? ', required' : ''}</span>
              {column.description && <span> · {column.description}</span>}
            </li>
          ))}
        </ul>
      </details>
      {file && (
        <p className="mt-2 text-xs text-[var(--color-success)]">
          {file.name} ({Math.max(1, Math.round(file.size / 1024)).toLocaleString()} KB)
        </p>
      )}
    </div>
  );
}

/** Upload CSV files to build a workspace from real data instead of generated data. */
export default function ImportForm({ onImported }: { onImported: (workspace: Workspace) => void }) {
  const nameId = useId();
  const companyId = useId();
  const { data: spec, isLoading, isError } = useImportSpec();
  const importMutation = useImportWorkspace();
  const [name, setName] = useState('');
  const [companyName, setCompanyName] = useState('');
  const [files, setFiles] = useState<Record<string, File | null>>({});
  const [result, setResult] = useState<WorkspaceImportResult | null>(null);

  const requiredMissing = spec?.some((table) => table.required && !files[table.table]) ?? true;
  const problems = getApiErrorDetailList<ImportProblem>(importMutation.error);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData();
    form.set('name', name.trim());
    if (companyName.trim()) form.set('company_name', companyName.trim());
    for (const [table, file] of Object.entries(files)) {
      if (file) form.set(table, file, file.name);
    }
    try {
      setResult(await importMutation.mutateAsync(form));
    } catch {
      // Shown from the mutation's error state below.
    }
  }

  if (result) {
    return (
      <div className="glass mt-8 animate-fade-in space-y-4 p-6">
        <p className="flex items-center gap-2 text-sm font-semibold text-[var(--color-success)]">
          <CheckCircle2 className="h-4 w-4" />
          Imported {result.customer_count.toLocaleString()} customers into {result.name}
        </p>
        {result.notes.length > 0 && (
          <ul className="space-y-1.5">
            {result.notes.map((note) => (
              <li key={note} className="flex items-start gap-2 text-xs text-[var(--color-text-secondary)]">
                <Info className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[var(--color-warning)]" />
                {note}
              </li>
            ))}
          </ul>
        )}
        <button type="button" className="btn-primary" onClick={() => onImported(result)}>
          Open workspace
          <ArrowRight className="h-4 w-4" />
        </button>
      </div>
    );
  }

  return (
    <form onSubmit={handleSubmit} className="glass mt-8 animate-fade-in space-y-5 p-6">
      <div>
        <h3 className="text-xs font-semibold uppercase tracking-wide text-[var(--color-primary-400)]">
          Import your data
        </h3>
        <p className="mt-2 max-w-2xl text-sm leading-relaxed text-[var(--color-text-tertiary)]">
          Upload one CSV per table. Only customers.csv is required; each other file adds
          signals the agents can use. Everything is checked before anything is saved, and the
          data is stored on this server&apos;s volume, readable by the owner and anyone given
          this workspace&apos;s token.
        </p>
      </div>

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <div>
          <label htmlFor={nameId} className="block text-xs font-medium text-[rgba(255,255,255,0.7)]">
            Workspace name
          </label>
          <input
            id={nameId}
            value={name}
            maxLength={80}
            onChange={(event) => setName(event.target.value)}
            placeholder="e.g. Q4 customer review"
            className="glass-input mt-1.5 w-full px-4 py-2.5 text-sm"
          />
        </div>
        <div>
          <label htmlFor={companyId} className="block text-xs font-medium text-[rgba(255,255,255,0.7)]">
            Company name <span className="text-[var(--color-text-tertiary)]">(optional)</span>
          </label>
          <input
            id={companyId}
            value={companyName}
            maxLength={80}
            onChange={(event) => setCompanyName(event.target.value)}
            placeholder="Shown in summaries"
            className="glass-input mt-1.5 w-full px-4 py-2.5 text-sm"
          />
        </div>
      </div>

      {isLoading ? (
        <Skeleton className="h-40 w-full" />
      ) : isError || !spec ? (
        <p className="text-sm text-[var(--color-danger)]">Couldn&apos;t load the import format.</p>
      ) : (
        <div className="space-y-3">
          {spec.map((table) => (
            <FileField
              key={table.table}
              spec={table}
              file={files[table.table] ?? null}
              onChange={(file) => setFiles((current) => ({ ...current, [table.table]: file }))}
            />
          ))}
        </div>
      )}

      {importMutation.isError && (
        <div className="rounded-lg border border-danger/30 bg-danger/10 p-3 text-sm text-[var(--color-danger)]">
          {problems ? (
            <>
              <p className="flex items-center gap-2 font-medium">
                <AlertTriangle className="h-4 w-4 shrink-0" />
                Fix these and upload again:
              </p>
              <ul className="mt-2 list-disc space-y-1 pl-6">
                {problems.map((problem) => (
                  <li key={`${problem.table}:${problem.message}`}>
                    <span className="font-mono">{problem.table}</span>: {problem.message}
                    {problem.rows.length > 0 && ` (lines ${problem.rows.join(', ')})`}
                  </li>
                ))}
              </ul>
            </>
          ) : (
            <p className="flex items-center gap-2">
              <AlertTriangle className="h-4 w-4 shrink-0" />
              {getApiErrorDetail(importMutation.error) ?? 'The import failed. Try again.'}
            </p>
          )}
        </div>
      )}

      <button
        type="submit"
        disabled={!name.trim() || requiredMissing || importMutation.isPending}
        className="btn-primary disabled:cursor-not-allowed disabled:opacity-50 disabled:shadow-none disabled:hover:translate-y-0"
      >
        {importMutation.isPending ? (
          <>
            <Loader2 className="h-4 w-4 animate-spin" />
            Checking and importing...
          </>
        ) : (
          <>
            <Upload className="h-4 w-4" />
            Import and analyze
          </>
        )}
      </button>
    </form>
  );
}
