import { StrictMode } from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { api, ApiError } from '../src/api/client';
import { ArchiveSearch } from '../src/pages/ArchiveSearch';
import {
  archiveLink,
  emptyFilters,
  filterParams,
  restoreFilters,
  searchRequest,
  sourcePath,
  verifiedSpan,
} from '../src/api/archiveSearch';
import { researcher, viewer } from './fixtures';
import { multipage } from './ocr-fixtures';
import { archiveHit, archiveResponse } from './archive-fixtures';
let user = researcher;
vi.mock('../src/auth/AuthProvider', () => ({ useAuth: () => ({ user }) }));
beforeEach(() => {
  user = researcher;
  vi.spyOn(api, 'documents').mockResolvedValue({
    items: [multipage],
    total: 1,
    offset: 0,
    limit: 50,
  });
  vi.spyOn(api, 'archiveSearch').mockResolvedValue(archiveResponse);
  vi.spyOn(api, 'document').mockResolvedValue(multipage);
});
afterEach(() => vi.restoreAllMocks());
function Back() {
  const navigate = useNavigate();
  return <button onClick={() => navigate(-1)}>Назад к поиску</button>;
}
function mount(entry = '/search') {
  return render(
    <StrictMode>
      <MemoryRouter initialEntries={[entry]}>
        <Routes>
          <Route path="/search" element={<ArchiveSearch />} />
          <Route path="/documents/:id/source" element={<Back />} />
          <Route path="/persons/:id/matches" element={<Back />} />
        </Routes>
      </MemoryRouter>
    </StrictMode>,
  );
}
function change(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}
function submit() {
  fireEvent.click(screen.getByRole('button', { name: 'Найти в архиве' }));
}

it('searches incomplete words through the existing prefix API and resets saved results', async () => {
  const { evidence } = archiveHit;
  const words = vi.spyOn(api, 'wordSearch').mockResolvedValue({
    schema_version: 'c-03.3',
    items: [{ ...evidence, schema_version: 'c-03.3', highlights: [] }],
    next_cursor: null,
    examined_pages: 1,
    candidate_budget: 100,
  });
  mount();
  change('Текст документа', 'Петр');
  change('Режим поиска', 'prefix');
  submit();
  expect(await screen.findByText('Петровъ Иванъ')).toBeVisible();
  expect(words).toHaveBeenCalledWith(
    expect.objectContaining({ text: 'Петр', limit: 20 }),
    expect.any(AbortSignal),
  );
  expect(api.archiveSearch).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Сбросить фильтры' }));
  expect(screen.getByLabelText('Текст документа')).toHaveValue('');
  expect(screen.getByLabelText('Режим поиска')).toHaveValue('normal');
  expect(screen.queryByText('Петровъ Иванъ')).not.toBeInTheDocument();
});

it('explains invalid spelling patterns and incomplete word limits before a request', () => {
  expect(() => searchRequest({ ...emptyFilters, mode: 'prefix', text: 'Пе' })).toThrow('три буквы');
  expect(() =>
    searchRequest({ ...emptyFilters, surname: 'Петров', given_name: 'Иван', spellings: 'Петрофф' }),
  ).toThrow('все заполненные части');
});
it('requires an explicit informative query, runs once in StrictMode and preserves the original OCR', async () => {
  mount();
  expect(api.archiveSearch).not.toHaveBeenCalled();
  submit();
  expect(await screen.findByRole('alert')).toHaveTextContent('хотя бы один');
  change('Текст документа', 'родился');
  expect(api.archiveSearch).not.toHaveBeenCalled();
  submit();
  await screen.findByRole('heading', { name: 'Личность ещё не установлена' });
  expect(api.archiveSearch).toHaveBeenCalledTimes(1);
  expect(api.archiveSearch).toHaveBeenCalledWith(
    expect.objectContaining({
      text: { text: 'родился', matching_mode: 'normal', requirement: 'required' },
    }),
    expect.any(AbortSignal),
  );
  expect(screen.getByText('Петровъ Иванъ')).toBeVisible();
  expect(document.querySelector('mark')).toBeNull();
  expect(screen.getByText(/Соответствие запросу:/)).toHaveTextContent('не вероятность');
  expect(
    screen.getByRole('link', { name: 'Открыть документ и распознанный текст' }),
  ).toHaveAttribute('href', '/documents/doc-1/source?page=page-2&version=ocr-2');
  expect(screen.getByText(/Страница 2/)).toBeVisible();
  expect(screen.queryByRole('button', { name: /Подтвердить/ })).not.toBeInTheDocument();
});
it('submits full names, all advanced criteria, fuzzy and approximate dates without requiring text', async () => {
  vi.spyOn(api, 'mentions').mockResolvedValue({ items: [], limit: 20, total: 0, offset: 0 });
  vi.spyOn(api, 'mention').mockRejectedValue(new ApiError(404));
  mount('/search?relative=mention-real&source=source-real&document=doc-real');
  expect(document.body).not.toHaveTextContent(/mention-real|doc-real|source-real/);
  change('Фамилия', 'Петров');
  change('Имя', 'Иван');
  change('Отчество', 'Петрович');
  change(
    'Варианты написания — каждый с новой строки',
    'Петровъ Иванъ Петровичъ\nПетрофф Иван Петрович',
  );
  change('Режим поиска', 'fuzzy');
  fireEvent.click(screen.getByText('Дополнительные фильтры'));
  for (const [label, value] of Object.entries({
    'Точность даты': 'approximate',
    'Дата или начало периода': '1860',
    'Тип даты': 'birth',
    Календарь: 'julian',
    'Условие даты': 'required',
    Место: 'Тула',
    'Тип места': 'residence',
    'Роль известного родственника': 'spouse',
    'Условие родства': 'required',
    'Вид документа': 'metric_book',
    Архив: 'ГАТО',
    Фонд: '123',
    Опись: '2',
    Дело: '45',
    Актуальность: 'true',
  }))
    change(label, value);
  submit();
  await screen.findByText('Петровъ Иванъ');
  expect(vi.mocked(api.archiveSearch).mock.calls[0][0]).toMatchObject({
    name: {
      surname: 'Петров',
      given_name: 'Иван',
      patronymic: 'Петрович',
      matching_mode: 'fuzzy',
      alternative_spellings: ['Петровъ Иванъ Петровичъ', 'Петрофф Иван Петрович'],
    },
    dates: [
      {
        semantic: 'birth',
        date: { precision: 'approximate', value: '1860', calendar: 'julian' },
        requirement: 'required',
      },
    ],
    places: [{ semantic: 'residence', value: 'Тула' }],
    relatives: [{ mention_id: 'mention-real', role: 'spouse', requirement: 'required' }],
    include_stale: true,
  });
  expect(vi.mocked(api.archiveSearch).mock.calls[0][0].sources).toHaveLength(7);
});
it('selects a document by title without displaying its internal key', async () => {
  mount();
  fireEvent.click(screen.getByText('Дополнительные фильтры'));
  await screen.findByRole('option', { name: new RegExp(multipage.title) });
  change('Документ-источник', multipage.id);
  expect(document.body).not.toHaveTextContent(multipage.id);
  submit();
  await waitFor(() => expect(api.archiveSearch).toHaveBeenCalled());
  expect(vi.mocked(api.archiveSearch).mock.calls[0][0].sources).toContainEqual({
    field: 'document_id',
    value: multipage.id,
    requirement: 'required',
  });
});
it('supports exact text, date ranges and source-only requests', () => {
  expect(
    searchRequest({
      ...emptyFilters,
      text: 'родился',
      mode: 'exact',
      date: '1857',
      date_to: '1863',
      precision: 'range',
    }),
  ).toMatchObject({
    text: { matching_mode: 'exact' },
    dates: [{ date: { precision: 'range', earliest: '1857', latest: '1863' } }],
  });
  expect(searchRequest({ ...emptyFilters, fond: '123' }).sources).toEqual([
    { field: 'archive', archive_key: 'fond', value: '123', requirement: 'required' },
  ]);
  expect(() => searchRequest({ ...emptyFilters, date: '1860', date_to: '1870' })).toThrow('период');
  expect(() =>
    searchRequest({ ...emptyFilters, spellings: Array(9).fill('Петров').join('\n') }),
  ).toThrow('до 8');
});
it('ignores URL tokens, restores filters without an automatic POST and handles empty results', async () => {
  vi.mocked(api.archiveSearch).mockResolvedValue({
    ...archiveResponse,
    items: [],
    matched_in_pool: 0,
  });
  mount('/search?surname=Петров&mode=fuzzy&precision=approximate&date=1860&access_token=secret');
  expect(screen.getByLabelText('Фамилия')).toHaveValue('Петров');
  expect(screen.getByLabelText('Режим поиска')).toHaveValue('fuzzy');
  expect(api.archiveSearch).not.toHaveBeenCalled();
  submit();
  await screen.findByText('Ничего не найдено');
  const restored = restoreFilters(new URLSearchParams('surname=Петров&token=secret'));
  expect(filterParams(restored).toString()).not.toMatch(/token|secret/);
});
it('paginates with identical committed criteria and returns to cached filters and page after source navigation', async () => {
  vi.mocked(api.archiveSearch)
    .mockResolvedValueOnce({
      ...archiveResponse,
      has_more: true,
      next_cursor: 'cursor-two',
      matched_in_pool: 25,
    })
    .mockResolvedValue({ ...archiveResponse, items: [{ ...archiveHit, hit_id: 'second' }] });
  mount();
  change('Текст документа', 'родился');
  submit();
  await screen.findByText('Петровъ Иванъ');
  change('Фамилия', 'Несохранённый фильтр');
  fireEvent.click(screen.getByRole('button', { name: 'Следующая страница' }));
  await screen.findByText(/Страница 2\./);
  expect(vi.mocked(api.archiveSearch).mock.calls[1][0]).toMatchObject({
    cursor: 'cursor-two',
    text: { text: 'родился' },
  });
  expect(vi.mocked(api.archiveSearch).mock.calls[1][0].name).toBeUndefined();
  fireEvent.click(screen.getByRole('link', { name: 'Открыть документ и распознанный текст' }));
  fireEvent.click(screen.getByRole('button', { name: 'Назад к поиску' }));
  await screen.findByText('Петровъ Иванъ');
  expect(screen.getByLabelText('Текст документа')).toHaveValue('родился');
  expect(screen.getByLabelText('Фамилия')).toHaveValue('');
  expect(api.archiveSearch).toHaveBeenCalledTimes(2);
  fireEvent.click(screen.getByRole('button', { name: 'Предыдущая страница' }));
  await waitFor(() => expect(api.archiveSearch).toHaveBeenCalledTimes(3));
  expect(vi.mocked(api.archiveSearch).mock.calls[2][0].cursor).toBeUndefined();
});
it('shows real pair navigation only for current extracted mentions and warns on stale evidence', async () => {
  const extracted = {
    ...archiveHit,
    evidence: {
      ...archiveHit.evidence,
      kind: 'extracted_mention' as const,
      original_name: 'Петров Иван',
      mention_id: 'mention-1',
    },
    match_review: { ...archiveHit.match_review, state: 'mention_pair_review' as const },
  };
  vi.mocked(api.archiveSearch).mockResolvedValue({
    ...archiveResponse,
    items: [
      extracted,
      {
        ...extracted,
        hit_id: 'stale',
        evidence: { ...extracted.evidence, current: false },
        match_review: { ...extracted.match_review, state: 'stale_evidence' },
      },
    ],
    truncated: true,
  });
  mount();
  change('Текст документа', 'Петров');
  submit();
  expect(
    await screen.findByRole('link', { name: 'Проверить сохранённые соответствия' }),
  ).toHaveAttribute('href', '/persons/mention-1/matches');
  expect(screen.getByText(/Результат устарел/)).toBeVisible();
  expect(screen.getByText(/Выборка ограничена/)).toBeVisible();
});
it.each([0, 401, 403, 422, 503])(
  'handles HTTP/network status %s and retries the same read-only query safely',
  async (status) => {
    vi.mocked(api.archiveSearch)
      .mockRejectedValueOnce(new ApiError(status))
      .mockResolvedValue(archiveResponse);
    mount();
    change('Текст документа', 'Петров');
    submit();
    await screen.findByRole('alert');
    fireEvent.click(screen.getByRole('button', { name: 'Повторить запрос' }));
    await screen.findByText('Петровъ Иванъ');
    expect(api.archiveSearch).toHaveBeenCalledTimes(2);
  },
);
it('restarts a stale cursor after 409 without displaying old results', async () => {
  vi.mocked(api.archiveSearch)
    .mockResolvedValueOnce({ ...archiveResponse, has_more: true, next_cursor: 'old' })
    .mockRejectedValueOnce(new ApiError(409))
    .mockResolvedValue(archiveResponse);
  mount();
  change('Текст документа', 'Петров');
  submit();
  await screen.findByText('Петровъ Иванъ');
  fireEvent.click(screen.getByRole('button', { name: 'Следующая страница' }));
  await screen.findByRole('alert');
  expect(screen.queryByText('Петровъ Иванъ')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Начать поиск заново' }));
  await screen.findByText('Петровъ Иванъ');
  expect(vi.mocked(api.archiveSearch).mock.calls[2][0].cursor).toBeUndefined();
});
it('locks repeated submit and cancels on leaving the page', async () => {
  let resolve!: (value: typeof archiveResponse) => void;
  vi.mocked(api.archiveSearch).mockImplementation(
    () =>
      new Promise((done) => {
        resolve = done;
      }),
  );
  const view = mount();
  change('Текст документа', 'Петров');
  submit();
  submit();
  expect(api.archiveSearch).toHaveBeenCalledTimes(1);
  expect(screen.getByRole('status')).toHaveTextContent('Ищем');
  const signal = vi.mocked(api.archiveSearch).mock.calls[0][1];
  view.unmount();
  expect(signal?.aborted).toBe(true);
  resolve(archiveResponse);
});
it('lets a viewer search and return from the cited source to the same results', async () => {
  user = viewer;
  mount('/search?text=Петров');
  expect(screen.getByLabelText('Текст документа')).toHaveValue('Петров');
  expect(api.archiveSearch).not.toHaveBeenCalled();
  submit();
  fireEvent.click(
    await screen.findByRole('link', { name: 'Открыть документ и распознанный текст' }),
  );
  fireEvent.click(screen.getByRole('button', { name: 'Назад к поиску' }));
  expect(await screen.findByText('Петровъ Иванъ')).toBeVisible();
  expect(api.archiveSearch).toHaveBeenCalledOnce();
});
it('limits restored filter values', () => {
  expect(restoreFilters(new URLSearchParams({ surname: 'а'.repeat(100) })).surname).toHaveLength(
    64,
  );
});
it('verifies original Unicode code point spans and rejects normalized or ambiguous coordinates', () => {
  expect(verifiedSpan('😀 Петровъ Иванъ', { start: 2, end: 15, quote: 'Петровъ Иванъ' })).toEqual({
    before: '😀 ',
    quote: 'Петровъ Иванъ',
    after: '',
  });
  for (const value of [
    { start: 3, end: 15, quote: 'Петровъ Иванъ' },
    { start: 2, end: 14, quote: 'петров иван' },
    { start: null, end: null, quote: 'Петровъ Иванъ' },
    { start: 2, end: 99, quote: 'Петровъ Иванъ' },
  ])
    expect(verifiedSpan('😀 Петровъ Иванъ', value)).toBeNull();
  expect(sourcePath({ ...archiveHit.evidence, document_id: 'doc/one' })).toContain('doc%2Fone');
});

it('renders an optional archive URL without sending auth and rejects executable URLs', async () => {
  vi.mocked(api.archiveSearch).mockResolvedValue({
    ...archiveResponse,
    items: [
      {
        ...archiveHit,
        evidence: { ...archiveHit.evidence, source_url: 'https://archive.example/catalogue/123' },
      },
    ],
  });
  mount();
  change('Текст документа', 'Петров');
  submit();
  expect(await screen.findByRole('link', { name: 'Архивный источник' })).toHaveAttribute(
    'href',
    'https://archive.example/catalogue/123',
  );
  expect(screen.getByRole('link', { name: 'Архивный источник' })).toHaveAttribute(
    'rel',
    'noreferrer noopener',
  );
});

it('accepts only http(s) archive links without embedded credentials', () => {
  for (const value of [
    'javascript:alert(1)',
    'data:text/html,bad',
    'https://user:password@archive.example',
    '/api/v1/private',
    'invalid',
    null,
  ])
    expect(archiveLink(value)).toBeNull();
});
