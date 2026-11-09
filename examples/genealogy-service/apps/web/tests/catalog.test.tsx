import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import { Catalog } from '../src/pages/Catalog';
import { api } from '../src/api/client';
import { document, researcher, viewer } from './fixtures';
let user = researcher;
vi.mock('../src/auth/AuthProvider', () => ({ useAuth: () => ({ user }) }));
afterEach(() => {
  vi.restoreAllMocks();
  user = researcher;
});
function setup(entry = '/documents') {
  vi.spyOn(api, 'document').mockResolvedValue(document);
  vi.spyOn(api, 'jobs').mockResolvedValue([]);
  render(
    <MemoryRouter initialEntries={[entry]}>
      <Catalog />
    </MemoryRouter>,
  );
}
it('loads catalogue with archive data, date, state, filtering and pagination', async () => {
  const list = vi
    .spyOn(api, 'documents')
    .mockResolvedValue({ items: [document], total: 11, offset: 0, limit: 10 });
  setup();
  expect(await screen.findByRole('link', { name: document.title })).toHaveAttribute(
    'href',
    '/documents/doc-1',
  );
  expect(await screen.findByText(/Государственный архив/)).toHaveTextContent(
    'Ф. 123 · Оп. 2 · Д. 45а',
  );
  expect(await screen.findByText('Заданий пока нет')).toBeVisible();
  fireEvent.change(screen.getByRole('combobox'), { target: { value: 'revision_list' } });
  await waitFor(() =>
    expect(list).toHaveBeenLastCalledWith('revision_list', 0, expect.any(AbortSignal)),
  );
  await screen.findByRole('link', { name: document.title });
  fireEvent.click(screen.getByRole('button', { name: 'Следующая страница' }));
  await waitFor(() =>
    expect(list).toHaveBeenLastCalledWith('revision_list', 10, expect.any(AbortSignal)),
  );
});
it('shows empty and error states and hides upload for viewers', async () => {
  user = viewer;
  vi.spyOn(api, 'documents').mockResolvedValue({ items: [], total: 0, offset: 0, limit: 10 });
  setup();
  expect(await screen.findByText('Начните с первого документа')).toBeVisible();
  expect(screen.queryByRole('link', { name: /Загрузить/ })).not.toBeInTheDocument();
});
it('reports catalogue errors', async () => {
  vi.spyOn(api, 'documents').mockRejectedValue(new Error('Нет связи'));
  setup();
  expect(await screen.findByRole('alert')).toHaveTextContent('Нет связи');
});
