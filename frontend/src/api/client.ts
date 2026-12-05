import {
  ACTIVE_WORKSPACE_TOKEN_STORAGE_KEY,
  ACTIVE_WORKSPACE_STORAGE_KEY,
  ADMIN_TOKEN_STORAGE_KEY,
  WORKSPACE_MISSING_EVENT,
} from '../constants/workspace';
import { ApiError, getApiErrorDetail } from './errors';

export interface WorkspaceCredentials {
  id: string;
  token: string | null;
}

export interface RequestOptions extends Omit<RequestInit, 'body'> {
  workspace?: WorkspaceCredentials;
}

export function getWorkspaceCredentials(): WorkspaceCredentials | undefined {
  const id = localStorage.getItem(ACTIVE_WORKSPACE_STORAGE_KEY);
  return id ? { id, token: localStorage.getItem(ACTIVE_WORKSPACE_TOKEN_STORAGE_KEY) } : undefined;
}

function handleMissingWorkspace(error: ApiError, path: string, workspace?: WorkspaceCredentials) {
  if (error.status !== 404 || !workspace) return;
  const detail = getApiErrorDetail(error);
  const missing = detail?.startsWith('Workspace database not found:') ||
    (detail === "This workspace doesn't exist." &&
      (!path.startsWith('/workspaces') || path === `/workspaces/${workspace.id}`));
  const active = getWorkspaceCredentials();
  // A response from an earlier workspace or token must not clear a newer session.
  if (!missing || active?.id !== workspace.id || active.token !== workspace.token) return;
  localStorage.removeItem(ACTIVE_WORKSPACE_STORAGE_KEY);
  localStorage.removeItem(ACTIVE_WORKSPACE_TOKEN_STORAGE_KEY);
  window.dispatchEvent(new CustomEvent(WORKSPACE_MISSING_EVENT, { detail: { workspaceId: workspace.id } }));
}

/** Headers that identify the caller: the owner passcode and the workspace. */
function credentialHeaders(workspace?: WorkspaceCredentials, base?: HeadersInit): Headers {
  const headers = new Headers(base);
  // Only a passcode the owner entered in this browser. A build-time env token
  // would be compiled into the public bundle for every visitor.
  const adminToken = localStorage.getItem(ADMIN_TOKEN_STORAGE_KEY);
  if (adminToken) headers.set('X-Admin-Token', adminToken);
  if (workspace?.id) {
    headers.set('X-Workspace-ID', workspace.id);
    // Without a token, the owner passcode above authorizes the request.
    if (workspace.token) headers.set('X-Workspace-Token', workspace.token);
  }
  return headers;
}

async function apiError(response: Response, path: string, workspace?: WorkspaceCredentials): Promise<ApiError> {
  const raw = await response.text();
  let data: unknown = raw || undefined;
  if (raw) {
    try { data = JSON.parse(raw); } catch { /* Proxies may return a plain-text error. */ }
  }
  const error = new ApiError(response.status, data);
  handleMissingWorkspace(error, path, workspace);
  return error;
}

export async function request<T>(path: string, options: RequestOptions = {}, body?: unknown): Promise<T> {
  const { workspace = getWorkspaceCredentials(), ...init } = options;
  const headers = credentialHeaders(workspace, init.headers);
  headers.set('Accept', 'application/json');
  // A FormData body (file upload) carries its own multipart content type.
  const isForm = typeof FormData !== 'undefined' && body instanceof FormData;
  if (body !== undefined && !isForm) headers.set('Content-Type', 'application/json');
  const response = await fetch(`/api${path}`, {
    ...init,
    headers,
    body: body === undefined ? undefined : isForm ? (body as FormData) : JSON.stringify(body),
  });
  if (!response.ok) throw await apiError(response, path, workspace);
  const raw = await response.text();
  let data: unknown = raw || undefined;
  if (raw) {
    try { data = JSON.parse(raw); } catch { /* Proxies may return a plain-text body. */ }
  }
  return data as T;
}

function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

/** Fetch a file from the API with the usual credentials and save it. */
export async function downloadFile(
  path: string,
  filename: string,
  save: (blob: Blob, filename: string) => void | Promise<void> = saveBlob,
): Promise<void> {
  const workspace = getWorkspaceCredentials();
  const response = await fetch(`/api${path}`, { headers: credentialHeaders(workspace) });
  if (!response.ok) throw await apiError(response, path, workspace);
  await save(await response.blob(), filename);
}

const api = {
  get: <T>(path: string, options?: RequestOptions) => request<T>(path, options),
  post: <T>(path: string, body?: unknown, options?: RequestOptions) => request<T>(path, { ...options, method: 'POST' }, body),
  delete: (path: string, options?: RequestOptions) => request<void>(path, { ...options, method: 'DELETE' }),
};
export default api;
