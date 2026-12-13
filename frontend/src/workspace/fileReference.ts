import {api} from '../shared/api';

export type WorkspaceFileInput = {path: string; sha256: string};

export function readWorkspaceFileReference(path: string, signal: AbortSignal, kind?: 'image') {
  const query = new URLSearchParams({path});
  if (kind) query.set('kind', kind);
  return api<WorkspaceFileInput>(`workspace/file-reference?${query}`, undefined, signal);
}
