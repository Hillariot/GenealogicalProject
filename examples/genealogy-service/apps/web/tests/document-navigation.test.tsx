import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, RouterProvider, Route, Routes } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { Catalog } from '../src/pages/Catalog';
import { DocumentPage } from '../src/pages/Document';
import { api, ApiError } from '../src/api/client';
import { document, researcher, viewer } from './fixtures';
import { page1 as page, ocr1 as recognition, structured } from './ocr-fixtures';
import { DraftGuardProvider } from '../src/navigation/DraftGuard';

let user = researcher;
vi.mock('../src/auth/AuthProvider', () => ({ useAuth: () => ({ user }) }));
vi.mock('../src/components/ScanViewer', () => ({ ScanViewer: () => <div>Оригинальный скан</div> }));
afterEach(() => {
  user = researcher;
  vi.restoreAllMocks();
});
function start(done: boolean, missing = false) {
  const doc = { ...document, pages: [page] };
  vi.spyOn(api, 'documents').mockResolvedValue({ items: [doc], total: 1, offset: 0, limit: 10 });
  vi.spyOn(api, 'document').mockResolvedValue(doc);
  vi.spyOn(api, 'jobs').mockResolvedValue([]);
  vi.spyOn(api, 'allResults').mockResolvedValue(done ? [recognition] : []);
  vi.spyOn(api, 'structured').mockResolvedValue(structured);
  vi.spyOn(api, 'image').mockResolvedValue(new Blob(['png'], { type: 'image/png' }));
  render(
    <RouterProvider
      router={createMemoryRouter(
        [
          {
            path: '*',
            element: (
              <DraftGuardProvider>
                <Routes>
                  <Route path="/documents" element={<Catalog />} />
                  <Route path="/documents/:id" element={<DocumentPage />} />
                </Routes>
              </DraftGuardProvider>
            ),
          },
        ],
        { initialEntries: ['/documents'] },
      )}
    />,
  );
  return async () => {
    const link = await screen.findByRole('link', {
      name: 'Просмотреть распознанный текст: ' + document.title,
    });
    if (missing) vi.mocked(api.document).mockRejectedValueOnce(new ApiError(404));
    await userEvent.click(link);
  };
}

it('opens the selected document and its existing OCR text viewer', async () => {
  const click = start(true);
  await click();
  expect(await screen.findByRole('heading', { name: document.title })).toBeVisible();
  expect(await screen.findByRole('textbox', { name: 'Текст страницы' })).toBeVisible();
  expect(window.document.getElementById('ocr')).toHaveFocus();
  expect(api.allResults).toHaveBeenCalledWith(document.id, expect.any(AbortSignal));
});
it('opens the document card with its existing not-yet-recognized state', async () => {
  const click = start(false);
  await click();
  expect(await screen.findByRole('heading', { name: document.title })).toBeVisible();
  expect(await screen.findByText(/Для этой страницы пока нет распознанного текста/)).toBeVisible();
});
it('lets a viewer search within a document and hides upload and processing', async () => {
  user = viewer;
  const click = start(false);
  await click();
  expect(await screen.findByRole('link', { name: 'Поиск в этом документе' })).toHaveAttribute(
    'href',
    '/search?document=doc-1',
  );
  await screen.findByText(/Для этой страницы пока нет распознанного текста/);
  expect(screen.queryByText('Добавить страницу', { selector: 'summary' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Обработать документ' })).not.toBeInTheDocument();
});
it('uses the existing missing-document error instead of another viewer route', async () => {
  const click = start(false, true);
  await click();
  expect(await screen.findByRole('alert')).toHaveTextContent('Запись не найдена или недоступна.');
});
