import type { Document, Job, User } from '../src/api/types';
export const researcher: User = { id: 'researcher', login: 'researcher', role: 'researcher' };
export const viewer: User = { id: 'viewer', login: 'viewer', role: 'viewer' };
export const document: Document = {
  visibility: 'shared',
  owner_id: null,
  id: 'doc-1',
  title: 'Метрическая книга 1897',
  kind: 'metric_book',
  description: null,
  created_at: '2026-11-08T10:00:00Z',
  updated_at: '2026-11-08T10:00:00Z',
  archive_reference: {
    id: 'archive-1',
    repository: 'Государственный архив',
    fond: '123',
    inventory: '2',
    file: '45а',
    sheets: '2 об.',
    description: null,
  },
  pages: [],
};
export const job: Job = {
  id: 'job-1',
  document_id: document.id,
  kind: 'recognition',
  status: 'queued',
  stage: 'awaiting_handler',
  created_at: document.created_at,
  started_at: null,
  finished_at: null,
  error: null,
  attempt_count: 1,
  max_attempts: 3,
  processing_enabled: false,
  rerun_requested: false,
  dispatch_error: null,
  pipeline_status: 'incomplete_module_c',
  attempts: [],
};
export function json(value: unknown, status = 200) {
  return new Response(JSON.stringify(value), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}
