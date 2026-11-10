import type { Artifact, Page, StructuredResult } from '../src/api/types';
import { document } from './fixtures';
export const page1: Page = {
  id: 'page-1',
  document_id: document.id,
  page_number: 1,
  archive_sheet: '2 об.',
  scan_number: '01',
  image_url: '/api/v1/documents/doc-1/pages/page-1/image',
  original_file: {
    id: 'file-1',
    mime_type: 'image/png',
    size_bytes: 100,
    sha256: 'a'.repeat(64),
    created_at: document.created_at,
  },
};
export const page2: Page = {
  ...page1,
  id: 'page-2',
  page_number: 2,
  image_url: '/api/v1/documents/doc-1/pages/page-2/image',
  original_file: { ...page1.original_file, id: 'file-2' },
};
export const multipage = { ...document, pages: [page1, page2] };
export const ocr1: Artifact = {
  id: 'ocr-1',
  document_id: document.id,
  page_id: page1.id,
  attempt_id: 'attempt-1',
  kind: 'recognition',
  origin: 'automatic',
  parent_version_id: null,
  sha256: '1'.repeat(64),
  created_at: document.created_at,
  payload: {
    stage: 'recognition',
    data: {
      text: 'Въ селѣ Ивановскомъ, ѣ, і, ѳ, ѵ.\n  Безъ перемѣнъ.  ',
      status: 'completed',
      quality_status: 'unverified',
    },
  },
};
export const ocr2: Artifact = {
  ...ocr1,
  id: 'ocr-2',
  page_id: page2.id,
  sha256: '2'.repeat(64),
  payload: {
    stage: 'recognition',
    data: { text: 'Страница вторая', status: 'partial', quality_status: 'unverified' },
  },
};
export const correction: Artifact = {
  ...ocr1,
  id: 'corrected-1',
  kind: 'correction',
  origin: 'researcher',
  parent_version_id: ocr1.id,
  sha256: '3'.repeat(64),
  created_at: '2026-11-08T11:00:00Z',
  payload: { stage: 'correction', data: { text: 'Ручная правка' } },
};
export const structured: StructuredResult = {
  schema_version: '1.0',
  document_id: document.id,
  genealogy_status: 'matching_available',
  pipeline_status: 'incomplete_module_c',
  relationships_status: 'pending',
  tree_status: 'pending',
  pages: [
    {
      page_id: page1.id,
      status: 'available',
      input_version_id: ocr1.id,
      artifact_version_id: 'extraction-1',
      mentions: [],
      facts: [],
    },
    { page_id: page2.id, status: 'not_extracted', mentions: [], facts: [] },
  ],
};
