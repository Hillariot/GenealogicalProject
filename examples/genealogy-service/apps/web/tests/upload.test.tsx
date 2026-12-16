import { beforeEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { api, ApiError } from '../src/api/client';
import { UploadForm, validateFile, MAX_UPLOAD_BYTES } from '../src/components/UploadForm';
import { researcher, viewer, document } from './fixtures';
let user = researcher;
vi.mock('../src/auth/AuthProvider', () => ({ useAuth: () => ({ user }) }));
beforeEach(() => {
  vi.restoreAllMocks();
  user = researcher;
});
function renderForm(props = {}) {
  return render(
    <MemoryRouter>
      <UploadForm onSuccess={vi.fn()} {...props} />
    </MemoryRouter>,
  );
}
it('denies viewer at the component boundary', () => {
  user = viewer;
  renderForm();
  expect(screen.getByText(/Загрузка доступна только/)).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Загрузить документ' })).not.toBeInTheDocument();
});
it('validates allowed formats and configured size', () => {
  expect(validateFile(new File(['bytes'], 'scan.tif', { type: 'application/octet-stream' }))).toBe(
    '',
  );
  expect(validateFile(new File(['bytes'], 'scan.pdf', { type: 'application/pdf' }))).toBe('');
  const big = new File(['x'], 'scan.png', { type: 'image/png' });
  Object.defineProperty(big, 'size', { value: MAX_UPLOAD_BYTES + 1 });
  expect(validateFile(big)).toMatch(/лимит/);
});

it('uploads a private photograph without archive fields or opening additional details', async () => {
  const upload = vi.spyOn(api, 'upload').mockResolvedValue(document);
  renderForm();
  const details = screen.getByText(/Дополнительно —/).closest('details')!;
  expect(details).not.toHaveAttribute('open');
  await userEvent.upload(screen.getByLabelText(/Скан документа/), new File(['image'], 'photo.jpg'));
  await userEvent.type(screen.getByLabelText('Название документа'), 'Семейная фотография');
  await userEvent.selectOptions(screen.getByLabelText('Тип документа'), 'other');
  await userEvent.selectOptions(screen.getByLabelText('Доступ к документу'), 'private');
  fireEvent.submit(screen.getByRole('form'));
  await waitFor(() => expect(upload).toHaveBeenCalledOnce());
  const data = upload.mock.calls[0][0];
  expect(data.get('kind')).toBe('other');
  expect(data.get('visibility')).toBe('private');
  for (const key of ['repository', 'fond', 'inventory', 'archive_file'])
    expect(data.has(key)).toBe(false);
});
it('submits complete archive metadata once while pending and remains locked after success', async () => {
  const onSuccess = vi.fn();
  let resolve!: (value: typeof document) => void;
  const upload = vi.spyOn(api, 'upload').mockImplementation(
    () =>
      new Promise((done) => {
        resolve = done;
      }),
  );
  renderForm({ onSuccess });
  const file = new File(['png'], 'scan.png', { type: 'image/png' });
  await userEvent.upload(screen.getByLabelText(/Скан документа/), file);
  await userEvent.type(screen.getByLabelText('Название документа'), 'Источник');
  for (const [label, value] of [
    ['Архив', 'ГАРФ'],
    ['Фонд', '1'],
    ['Опись', '2'],
    ['Дело', '3'],
    ['Лист', '4 об.'],
    ['Номер скана', 'scan-01'],
  ])
    await userEvent.type(screen.getByLabelText(label), value);
  const form = screen.getByRole('form');
  fireEvent.submit(form);
  fireEvent.submit(form);
  expect(upload).toHaveBeenCalledOnce();
  const payload = upload.mock.calls[0][0];
  expect(payload.get('archive_file')).toBe('3');
  expect(payload.get('archive_sheet')).toBe('4 об.');
  expect(payload.get('file')).toBe(file);
  resolve(document);
  await waitFor(() => expect(onSuccess).toHaveBeenCalledWith(document.id));
  fireEvent.submit(form);
  expect(upload).toHaveBeenCalledOnce();
});
it('blocks blind retries after an uncertain acknowledgement', async () => {
  vi.spyOn(api, 'upload').mockRejectedValue(new ApiError(503));
  renderForm();
  await userEvent.upload(
    screen.getByLabelText(/Скан документа/),
    new File(['png'], 'scan.png', { type: 'image/png' }),
  );
  await userEvent.type(screen.getByLabelText('Название документа'), 'Источник');
  fireEvent.submit(screen.getByRole('form'));
  expect(await screen.findByText(/Сервер мог сохранить/)).toBeVisible();
  expect(screen.getByRole('button', { name: 'Загрузить документ' })).toBeDisabled();
  await userEvent.click(screen.getByRole('checkbox'));
  expect(screen.getByRole('button', { name: 'Загрузить документ' })).toBeEnabled();
});
it('shows format errors from the server and sends only page fields for additions', async () => {
  const upload = vi.spyOn(api, 'upload').mockRejectedValue(new ApiError(415));
  renderForm({ documentId: document.id, nextPage: 7 });
  await userEvent.upload(
    screen.getByLabelText(/Скан документа/),
    new File(['bad'], 'scan.png', { type: 'image/png' }),
  );
  fireEvent.submit(screen.getByRole('form'));
  expect(await screen.findByRole('alert')).toHaveTextContent('Неподдерживаемый формат файла');
  const data = upload.mock.calls[0][0];
  expect(data.get('page_number')).toBe('7');
  expect(data.has('kind')).toBe(false);
  expect(data.has('title')).toBe(false);
  expect(upload.mock.calls[0][1]).toBe(document.id);
});

it.each(['png', 'jpg', 'jpeg', 'tif', 'tiff', 'webp', 'bmp', 'JPG'])(
  'allows the %s extension without trusting browser MIME',
  (extension) => {
    expect(
      validateFile(new File(['image'], 'scan.' + extension, { type: 'application/octet-stream' })),
    ).toBe('');
  },
);
it('rejects a disallowed extension even with an image MIME, and empty files', () => {
  expect(validateFile(new File(['image'], 'scan.exe', { type: 'image/png' }))).toBe(
    'Неподдерживаемый формат файла',
  );
  expect(validateFile(new File([], 'scan.png', { type: 'image/png' }))).toBe('Файл пустой');
});
it('previews GEDCOM before sending the confirmed file and its checksum', async () => {
  const onSuccess = vi.fn();
  const sha256 = 'a'.repeat(64);
  const preview = vi.spyOn(api, 'previewGedcom').mockResolvedValue({
    sha256,
    version: '7.0',
    people: [{ source_id: '@I1@', name: 'Иван Петров', events: [] }],
    relationships: [],
    warnings: [],
  });
  const confirm = vi.spyOn(api, 'confirmGedcom').mockResolvedValue(document);
  const upload = vi.spyOn(api, 'upload');
  renderForm({ onSuccess });
  const file = new File(['gedcom'], 'family.ged');
  fireEvent.change(screen.getByLabelText(/Скан документа/), { target: { files: [file] } });
  fireEvent.change(screen.getByLabelText('Название документа'), {
    target: { value: 'Семья Петровых' },
  });
  fireEvent.submit(screen.getByRole('form'));
  expect(preview).toHaveBeenCalledOnce();
  expect(await screen.findByText('Иван Петров')).toBeVisible();
  expect(preview.mock.calls[0][0]).toBe(file);
  expect(confirm).not.toHaveBeenCalled();
  expect(onSuccess).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Подтвердить импорт' }));
  await waitFor(() => expect(onSuccess).toHaveBeenCalledWith(document.id));
  const submitted = confirm.mock.calls[0][0];
  expect(submitted.get('file')).toBe(file);
  expect(submitted.get('preview_sha256')).toBe(sha256);
  expect(upload).not.toHaveBeenCalled();
});

it('requires a mapped review before confirming SQLite import', async () => {
  const onSuccess = vi.fn();
  const inspected = vi.spyOn(api, 'previewTabular').mockResolvedValue({
    format: 'sqlite',
    tables: [
      { name: 'edges', columns: ['from', 'to', 'kind'], rows: [['1', '2', 'parent']] },
      {
        name: 'people',
        columns: ['id', 'name'],
        rows: [
          ['1', 'Anna'],
          ['2', 'Lev'],
        ],
      },
    ],
  });
  const sha256 = 'b'.repeat(64);
  const review = vi.spyOn(api, 'reviewTabular').mockResolvedValue({
    sha256,
    person_count: 2,
    relationship_count: 1,
    people: [{ source_id: '1', name: 'Anna', facts: {} }],
    relationships: [{ subject: '1', target: '2', kind: 'parent' }],
    warnings: [],
  });
  const confirm = vi.spyOn(api, 'confirmTabular').mockResolvedValue(document);
  const upload = vi.spyOn(api, 'upload');
  renderForm({ onSuccess });
  const file = new File(['example'], 'family.sqlite3');
  fireEvent.change(screen.getByLabelText(/Скан документа/), { target: { files: [file] } });
  fireEvent.change(screen.getByLabelText('Название документа'), {
    target: { value: 'Семейная база' },
  });
  fireEvent.submit(screen.getByRole('form'));
  expect(inspected.mock.calls[0][0]).toBe(file);
  await screen.findByRole('heading', { name: 'Сопоставление полей SQLite' });
  expect(screen.getByRole('button', { name: 'Проверить сопоставление' })).toBeDisabled();
  fireEvent.change(screen.getByLabelText('Таблица людей'), { target: { value: 'people' } });
  expect(screen.getByRole('cell', { name: 'Anna' })).toBeVisible();
  fireEvent.change(screen.getByLabelText('Полное имя'), { target: { value: 'name' } });
  fireEvent.change(screen.getByLabelText('Идентификатор человека', { exact: true }), {
    target: { value: 'id' },
  });
  fireEvent.change(screen.getByLabelText('Таблица связей'), { target: { value: 'edges' } });
  fireEvent.change(screen.getByLabelText('Идентификатор первого человека'), {
    target: { value: 'from' },
  });
  fireEvent.change(screen.getByLabelText('Идентификатор второго человека'), {
    target: { value: 'to' },
  });
  fireEvent.change(screen.getByLabelText('Тип связи'), { target: { value: 'kind' } });
  fireEvent.click(screen.getByRole('button', { name: 'Проверить сопоставление' }));
  await screen.findByRole('heading', { name: 'Результат проверки' });
  expect(review).toHaveBeenCalledOnce();
  expect(confirm).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Подтвердить импорт' }));
  await waitFor(() => expect(onSuccess).toHaveBeenCalledWith(document.id));
  const sent = confirm.mock.calls[0][0];
  expect(sent.get('file')).toBe(file);
  expect(sent.get('review_sha256')).toBe(sha256);
  expect(JSON.parse(String(sent.get('mapping')))).toEqual({
    people_table: 'people',
    people: { name: 'name', id: 'id' },
    relationships_table: 'edges',
    relationships: { subject: 'from', target: 'to', kind: 'kind' },
  });
  expect(upload).not.toHaveBeenCalled();
});

it('does not send an invalid file or create an OCR request', () => {
  const upload = vi.spyOn(api, 'upload');
  renderForm();
  fireEvent.change(screen.getByLabelText(/Скан документа/), {
    target: { files: [new File(['image'], 'scan.exe', { type: 'image/png' })] },
  });
  fireEvent.submit(screen.getByRole('form'));
  expect(upload).not.toHaveBeenCalled();
  expect(screen.getByRole('alert')).toHaveTextContent('Неподдерживаемый формат файла');
});

it('sends selected private visibility only for a new document', async () => {
  const upload = vi.spyOn(api, 'upload').mockResolvedValue(document);
  renderForm();
  await userEvent.upload(
    screen.getByLabelText(/Скан документа/),
    new File(['png'], 'scan.png', { type: 'image/png' }),
  );
  await userEvent.type(screen.getByLabelText('Название документа'), 'Private source');
  await userEvent.selectOptions(screen.getByLabelText('Доступ к документу'), 'private');
  fireEvent.submit(screen.getByRole('form'));
  await waitFor(() => expect(upload).toHaveBeenCalledOnce());
  expect(upload.mock.calls[0][0].get('visibility')).toBe('private');
});
