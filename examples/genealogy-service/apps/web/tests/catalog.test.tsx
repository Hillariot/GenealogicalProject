import userEvent from '@testing-library/user-event';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import { Catalog } from '../src/pages/Catalog';
import { api } from '../src/api/client';
import { document, job, researcher, viewer } from './fixtures';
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
  expect(api.document).not.toHaveBeenCalled();
  expect(api.jobs).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText('Тип документа'), { target: { value: 'revision_list' } });
  await waitFor(() =>
    expect(list).toHaveBeenLastCalledWith('revision_list', 0, expect.any(AbortSignal), 10),
  );
  await screen.findByRole('link', { name: document.title });
  fireEvent.click(screen.getByRole('button', { name: 'Следующая страница' }));
  await waitFor(() =>
    expect(list).toHaveBeenLastCalledWith('revision_list', 10, expect.any(AbortSignal), 10),
  );
});

it('retains existing rows during deletion and fences an in-flight older catalogue response', async () => {
  const second = { ...document, id: 'doc-2', title: 'Второй документ', latest_job: job };
  const third = { ...document, id: 'doc-3', title: 'Третий документ' };
  let release: (value: Awaited<ReturnType<typeof api.documents>>) => void = () => {};
  const list = vi
    .spyOn(api, 'documents')
    .mockResolvedValueOnce({ items: [document, second, third], total: 3, offset: 0, limit: 10 })
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          release = resolve;
        }),
    )
    .mockResolvedValue({ items: [second, third], total: 2, offset: 0, limit: 10 });
  vi.spyOn(api, 'deleteDocument').mockResolvedValue({
    document_id: document.id,
    deleted: true,
    cleanup_pending: false,
  });
  setup();
  const retained = await screen.findByRole('link', { name: second.title });
  fireEvent.click(screen.getByRole('button', { name: /^Обновить$/ }));
  await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
  await userEvent.click(screen.getByRole('button', { name: 'Удалить: ' + document.title }));
  await userEvent.click(screen.getByRole('button', { name: 'Удалить документ' }));
  await waitFor(() =>
    expect(screen.queryByRole('link', { name: document.title })).not.toBeInTheDocument(),
  );
  release({ items: [document, second, third], total: 3, offset: 0, limit: 10 });
  await waitFor(() => expect(list).toHaveBeenCalledTimes(3));
  expect(screen.getByRole('link', { name: second.title })).toBe(retained);
  expect(screen.queryByRole('link', { name: document.title })).not.toBeInTheDocument();
  expect(api.jobs).not.toHaveBeenCalled();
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

it('resets the kind, page and page size and refreshes the archive', async () => {
  const list = vi
    .spyOn(api, 'documents')
    .mockResolvedValue({ items: [], total: 0, offset: 20, limit: 20 });
  setup('/documents?kind=revision_list&offset=20&limit=20');
  await screen.findByText('На этой странице документов нет');
  fireEvent.click(screen.getByRole('button', { name: 'Сбросить фильтры' }));
  await waitFor(() => expect(list).toHaveBeenLastCalledWith('', 0, expect.any(AbortSignal), 10));
  expect(screen.getByLabelText('Тип документа')).toHaveValue('');
  expect(screen.getByLabelText('Источников на странице')).toHaveValue('10');
  expect(await screen.findByText('Начните с первого документа')).toBeVisible();
});

it('requires confirmation and updates the list after deleting the selected document', async () => {
  const list = vi
    .spyOn(api, 'documents')
    .mockResolvedValueOnce({ items: [document], total: 1, offset: 0, limit: 10 })
    .mockResolvedValue({ items: [], total: 0, offset: 0, limit: 10 });
  const remove = vi
    .spyOn(api, 'deleteDocument')
    .mockResolvedValue({ document_id: document.id, deleted: true, cleanup_pending: false });
  setup();
  await userEvent.click(await screen.findByRole('button', { name: 'Удалить: ' + document.title }));
  expect(await screen.findByRole('dialog', { name: 'Удалить документ?' })).toBeVisible();
  expect(
    screen.getByText(
      'Вы действительно хотите удалить этот документ? Это действие нельзя отменить.',
    ),
  ).toBeVisible();
  expect(remove).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole('button', { name: 'Удалить документ' }));
  expect(await screen.findByText('Начните с первого документа')).toBeVisible();
  expect(remove).toHaveBeenCalledExactlyOnceWith(document.id, expect.any(AbortSignal));
  expect(list).toHaveBeenCalledTimes(2);
  expect(screen.getByText('Документ удалён.')).toBeVisible();
});

it('cancel leaves the document list and backend unchanged', async () => {
  const list = vi
    .spyOn(api, 'documents')
    .mockResolvedValue({ items: [document], total: 1, offset: 0, limit: 10 });
  const remove = vi.spyOn(api, 'deleteDocument');
  setup();
  await userEvent.click(await screen.findByRole('button', { name: 'Удалить: ' + document.title }));
  await userEvent.click(screen.getByRole('button', { name: 'Отмена' }));
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(remove).not.toHaveBeenCalled();
  expect(list).toHaveBeenCalledOnce();
  expect(screen.getByRole('link', { name: document.title })).toBeVisible();
});

it('hides deletion for a viewer with visible documents', async () => {
  user = viewer;
  vi.spyOn(api, 'documents').mockResolvedValue({
    items: [document],
    total: 1,
    offset: 0,
    limit: 10,
  });
  setup();
  await screen.findByRole('link', { name: document.title });
  expect(screen.queryByRole('button', { name: /Удалить/ })).not.toBeInTheDocument();
});

it('keeps the document and explains a deletion error without replaying the request', async () => {
  vi.spyOn(api, 'documents').mockResolvedValue({
    items: [document],
    total: 1,
    offset: 0,
    limit: 10,
  });
  const remove = vi
    .spyOn(api, 'deleteDocument')
    .mockRejectedValue(new Error('Документ используется общими свидетельствами.'));
  setup();
  await userEvent.click(await screen.findByRole('button', { name: 'Удалить: ' + document.title }));
  await userEvent.click(screen.getByRole('button', { name: 'Удалить документ' }));
  expect(await screen.findByRole('alert')).toHaveTextContent(
    'Не удалось удалить документ. Документ используется общими свидетельствами.',
  );
  expect(screen.getByRole('link', { name: document.title })).toBeVisible();
  expect(remove).toHaveBeenCalledOnce();
});

it('reports deferred physical cleanup after logical deletion and refreshes the catalogue', async () => {
  vi.spyOn(api, 'documents')
    .mockResolvedValueOnce({ items: [document], total: 1, offset: 0, limit: 10 })
    .mockResolvedValue({ items: [], total: 0, offset: 0, limit: 10 });
  vi.spyOn(api, 'deleteDocument').mockResolvedValue({
    document_id: document.id,
    deleted: true,
    cleanup_pending: true,
  });
  setup();
  await userEvent.click(await screen.findByRole('button', { name: 'Удалить: ' + document.title }));
  await userEvent.click(screen.getByRole('button', { name: 'Удалить документ' }));
  expect(
    await screen.findByText('Документ удалён. Очистка файлов ожидает повторной попытки.'),
  ).toBeVisible();
});

it('points the overview button at the existing OCR section with an explicit accessible label', async () => {
  vi.spyOn(api, 'documents').mockResolvedValue({
    items: [document],
    total: 1,
    offset: 0,
    limit: 10,
  });
  setup();
  const link = await screen.findByRole('link', {
    name: 'Просмотреть распознанный текст: ' + document.title,
  });
  expect(link).toHaveAttribute('href', '/documents/' + document.id + '#ocr');
  expect(link).toHaveAttribute('title', 'Просмотреть распознанный текст');
  expect(link).toHaveTextContent('Обзор');
  expect(screen.getByRole('link', { name: document.title })).toHaveAttribute(
    'href',
    '/documents/' + document.id,
  );
});

it('changes page size, resets offset, preserves kind and paginates by the selected size', async () => {
  const list = vi
    .spyOn(api, 'documents')
    .mockResolvedValue({ items: [document], total: 151, offset: 0, limit: 10 });
  setup('/documents?kind=metric_book&offset=20');
  await screen.findByRole('link', { name: document.title });
  expect(list).toHaveBeenLastCalledWith('metric_book', 20, expect.any(AbortSignal), 10);
  expect(screen.getByRole('heading', { name: 'Все документы' })).toHaveTextContent(
    /^Все документы$/,
  );
  fireEvent.change(screen.getByLabelText('Источников на странице'), { target: { value: '20' } });
  await waitFor(() =>
    expect(list).toHaveBeenLastCalledWith('metric_book', 0, expect.any(AbortSignal), 20),
  );
  await screen.findByRole('link', { name: document.title });
  fireEvent.click(screen.getByRole('button', { name: 'Следующая страница' }));
  await waitFor(() =>
    expect(list).toHaveBeenLastCalledWith('metric_book', 20, expect.any(AbortSignal), 20),
  );
  fireEvent.change(screen.getByLabelText('Источников на странице'), { target: { value: '50' } });
  await waitFor(() =>
    expect(list).toHaveBeenLastCalledWith('metric_book', 0, expect.any(AbortSignal), 50),
  );
  await screen.findByRole('link', { name: document.title });
  fireEvent.click(screen.getByRole('button', { name: 'Следующая страница' }));
  await waitFor(() =>
    expect(list).toHaveBeenLastCalledWith('metric_book', 50, expect.any(AbortSignal), 50),
  );
  await screen.findByRole('link', { name: document.title });
  fireEvent.click(screen.getByRole('button', { name: 'Предыдущая страница' }));
  await waitFor(() =>
    expect(list).toHaveBeenLastCalledWith('metric_book', 0, expect.any(AbortSignal), 50),
  );
});

it.each([
  ['limit=50&offset=79', 50, 50],
  ['limit=17&offset=-2', 0, 10],
  ['limit=Infinity&offset=Infinity', 0, 10],
])('bounds malformed catalogue query %s', async (query, offset, limit) => {
  const list = vi
    .spyOn(api, 'documents')
    .mockResolvedValue({ items: [], total: 0, offset: 0, limit: 10 });
  setup('/documents?' + query);
  await waitFor(() =>
    expect(list).toHaveBeenCalledWith('', offset, expect.any(AbortSignal), limit),
  );
  expect(screen.getByLabelText('Источников на странице')).toHaveValue(String(limit));
});

it('returns to the preceding 50-item page after deleting its last document', async () => {
  const list = vi
    .spyOn(api, 'documents')
    .mockResolvedValue({ items: [document], total: 51, offset: 50, limit: 50 });
  vi.spyOn(api, 'deleteDocument').mockResolvedValue({
    document_id: document.id,
    deleted: true,
    cleanup_pending: false,
  });
  setup('/documents?limit=50&offset=50');
  await userEvent.click(await screen.findByRole('button', { name: 'Удалить: ' + document.title }));
  await userEvent.click(screen.getByRole('button', { name: 'Удалить документ' }));
  await waitFor(() => expect(list).toHaveBeenLastCalledWith('', 0, expect.any(AbortSignal), 50));
});
