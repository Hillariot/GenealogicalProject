import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { api } from '../src/api/client';
import type { OpenListImportPreview, OpenListImportRead } from '../src/api/openlist';
import { OpenListImportPanel } from '../src/components/OpenListImport';

afterEach(() => vi.restoreAllMocks());

const plan: OpenListImportPreview = {
  review_id: '61a51fe1-7cbc-4ad6-86f2-e2436342ea9b',
  mention_id: 'mention-local',
  local_record_id: 'record-local',
  preview_sha256: 'a'.repeat(64),
  provenance: {
    source: {
      provider: 'openlist',
      site: 'ru.openlist.wiki',
      page_id: 42,
      title: 'Иванов Иван',
      url: 'https://ru.openlist.wiki/Synthetic_42',
    },
    source_name: 'Открытый список',
    source_id: 'openlist:ru:42',
    revision_id: 7,
    retrieved_at: '2026-11-28T00:00:00Z',
    content_sha256: '0'.repeat(64),
    provenance_details: {
      mode: 'live',
      revision_url: 'https://ru.openlist.wiki/index.php?curid=42&oldid=7',
      license_status: 'site_text_terms',
      source_license: 'CC BY-SA 3.0',
      source_license_url: 'https://creativecommons.org/licenses/by-sa/3.0/',
      terms_url: 'https://ru.openlist.wiki/Открытый_список:Условия_использования',
      transformations: ['Selected assertions'],
    },
  },
  items: [
    {
      assertion: {
        id: 'birth-1',
        predicate: 'birth_date',
        value: { value: '1900', precision: 'approximate' },
        quote: '|дата рождения=около 1900',
        status: 'proposed',
        contradicts_ids: [],
      },
      already_imported: false,
      differing_values: [{ id: 'local-birth', value: { value: '1902', precision: 'exact' } }],
    },
    {
      assertion: {
        id: 'occupation-1',
        predicate: 'occupation',
        value: { value: 'Учитель', precision: 'exact' },
        quote: '|профессия=Учитель',
        status: 'proposed',
        contradicts_ids: [],
      },
      already_imported: true,
      differing_values: [],
    },
  ],
};

it('shows conflicting evidence and sends only the facts explicitly selected from the preview', async () => {
  const preview = vi.spyOn(api, 'previewOpenListImport').mockResolvedValue(plan);
  const saved: OpenListImportRead = {
    id: '26cb7a3e-6731-42c3-9d90-a787314c9273',
    review_id: plan.review_id,
    mention_id: plan.mention_id,
    local_record_id: plan.local_record_id,
    author_id: 'researcher',
    created_at: '2026-11-28T00:01:00Z',
    provenance: plan.provenance,
    document_id: 'doc-source',
    extraction_id: 'extract-source',
    imported_mention_id: 'mention-source',
    selected_assertion_ids: ['birth-1'],
    imported: [{ ...plan.items[0], fact_id: 'fact-birth' }],
  };
  const confirm = vi.spyOn(api, 'confirmOpenListImport').mockResolvedValue(saved);
  render(
    <MemoryRouter>
      <OpenListImportPanel reviewId={plan.review_id} />
    </MemoryRouter>,
  );
  expect(preview).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Открыть предпросмотр импорта' }));
  const field = await screen.findByRole('checkbox', {
    name: /Дата рождения.*1900.*Приблизительно/,
  });
  expect(field).not.toBeChecked();
  expect(screen.getByText(/Расхождение с сохранёнными сведениями.*1902/)).toBeVisible();
  fireEvent.click(screen.getByText('Источник и условия использования'));
  expect(screen.getByRole('link', { name: 'CC BY-SA 3.0' })).toBeVisible();
  expect(screen.getByRole('checkbox', { name: /Учитель/ })).toBeDisabled();
  expect(screen.getByRole('button', { name: /Импортировать выбранное/ })).toBeDisabled();
  expect(confirm).not.toHaveBeenCalled();

  fireEvent.click(field);
  fireEvent.click(screen.getByRole('button', { name: /Импортировать выбранное/ }));
  expect(confirm).toHaveBeenCalledWith({
    review_id: plan.review_id,
    request_id: expect.any(String),
    preview_sha256: plan.preview_sha256,
    assertion_ids: ['birth-1'],
  });
  expect(await screen.findByRole('link', { name: 'Открыть документ-источник' })).toHaveAttribute(
    'href',
    '/documents/doc-source',
  );
  const exported = screen.getByRole('link', { name: 'Скачать квитанцию JSON' });
  const contents = exported.getAttribute('href')!.split(',')[1];
  expect(
    JSON.parse(decodeURIComponent(contents)).provenance.provenance_details.source_license,
  ).toBe('CC BY-SA 3.0');
});
