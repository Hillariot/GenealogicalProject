import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, afterEach, expect, it, vi } from 'vitest';
import { ArchiveSearch } from '../src/pages/ArchiveSearch';
import { ArchiveSource } from '../src/pages/ArchiveSource';
import { api, ApiError } from '../src/api/client';
import { multipage, ocr2 } from './ocr-fixtures';
import { archiveHit, archiveResponse } from './archive-fixtures';
import { researcher } from './fixtures';
vi.mock('../src/auth/AuthProvider', () => ({ useAuth: () => ({ user: researcher }) }));
vi.mock('../src/components/ScanViewer', () => ({
  ScanViewer: ({ page }: { page: { id: string } }) => <p>Защищённый скан {page.id}</p>,
}));
beforeEach(() => {
  vi.spyOn(api, 'document').mockResolvedValue(multipage);
  vi.spyOn(api, 'result').mockResolvedValue({
    ...ocr2,
    payload: { data: { text: '😀 Петровъ Иванъ' } },
  });
});
afterEach(() => vi.restoreAllMocks());
function mount(evidence: unknown = archiveHit.evidence, search = '?page=page-2&version=ocr-2') {
  return render(
    <MemoryRouter
      initialEntries={[
        { pathname: '/documents/doc-1/source', search, state: { searchEvidence: evidence } },
      ]}
    >
      <Routes>
        <Route path="/documents/:id/source" element={<ArchiveSource />} />
      </Routes>
    </MemoryRouter>,
  );
}
it('loads the exact page and version, preserves original text and highlights only the verified quote', async () => {
  mount({ ...archiveHit.evidence, current: false });
  expect(await screen.findByRole('heading', { name: 'Текст цитируемой версии' })).toBeVisible();
  expect(api.result).toHaveBeenCalledWith('doc-1', 'ocr-2', expect.any(AbortSignal));
  expect(screen.getByText('Защищённый скан page-2')).toBeVisible();
  expect(document.querySelector('mark')).toHaveTextContent('Петровъ Иванъ');
  expect(document.querySelector('pre')?.textContent).toBe('😀 Петровъ Иванъ');
  expect(screen.getByText(/Показан именно его исторический текст/)).toBeVisible();
  expect(screen.getByText(/Государственный архив/)).toBeVisible();
});
it('opens the cited scan and OCR directly from a document-scoped search', async () => {
  const search = vi.spyOn(api, 'archiveSearch').mockResolvedValue(archiveResponse);
  render(
    <MemoryRouter initialEntries={['/search?document=doc-1']}>
      <Routes>
        <Route path="/search" element={<ArchiveSearch />} />
        <Route path="/documents/:id/source" element={<ArchiveSource />} />
      </Routes>
    </MemoryRouter>,
  );
  fireEvent.click(screen.getByRole('button', { name: 'Найти в архиве' }));
  fireEvent.click(
    await screen.findByRole('link', { name: 'Открыть документ и распознанный текст' }),
  );
  expect(search).toHaveBeenCalledWith(
    expect.objectContaining({
      sources: [{ field: 'document_id', value: 'doc-1', requirement: 'required' }],
    }),
    expect.any(AbortSignal),
  );
  expect(await screen.findByText('Защищённый скан page-2')).toBeVisible();
  expect(api.result).toHaveBeenCalledWith('doc-1', 'ocr-2', expect.any(AbortSignal));
  expect(document.querySelector('mark')).toHaveTextContent('Петровъ Иванъ');
});
it('does not highlight incorrect spans or borrowed evidence from another version', async () => {
  mount({ ...archiveHit.evidence, start: 0, end: 12 });
  await screen.findByRole('heading', { name: 'Текст цитируемой версии' });
  expect(document.querySelector('mark')).toBeNull();
  expect(screen.getByText(/координаты цитаты не подтверждены/)).toBeVisible();
});
it('supports a direct version link without navigation state', async () => {
  mount(null);
  await screen.findByRole('heading', { name: 'Текст цитируемой версии' });
  expect(screen.getByText(/Она может отличаться от актуального текста/)).toBeVisible();
});
it('refuses to substitute a current version when the requested page/version is invalid', async () => {
  vi.mocked(api.result).mockResolvedValue({ ...ocr2, page_id: 'page-1' });
  mount();
  expect(await screen.findByRole('alert')).toHaveTextContent('не относится');
  expect(
    screen.queryByRole('heading', { name: 'Текст цитируемой версии' }),
  ).not.toBeInTheDocument();
});
it.each([401, 403, 404, 503])('handles source HTTP %s and offers retry', async (status) => {
  vi.mocked(api.result).mockRejectedValueOnce(new ApiError(status));
  mount();
  await screen.findByRole('alert');
  fireEvent.click(screen.getByRole('button', { name: 'Повторить запрос' }));
  await screen.findByRole('heading', { name: 'Текст цитируемой версии' });
});
