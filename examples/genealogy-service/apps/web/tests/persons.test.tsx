import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { api, ApiError } from '../src/api/client';
import type { CataloguePerson } from '../src/api/persons';
import { Persons } from '../src/pages/Persons';
import { PersonMatches } from '../src/pages/PersonMatches';
import { PersonSearch } from '../src/pages/PersonSearch';
import { catalogueParams } from '../src/persons/catalogue';
afterEach(() => vi.restoreAllMocks());
beforeEach(() => {
  vi.spyOn(api, 'document').mockResolvedValue({
    id: 'doc-1',
    title: 'Документ',
    pages: [],
  } as unknown as Awaited<ReturnType<typeof api.document>>);
  vi.spyOn(api, 'documents').mockResolvedValue({ items: [], total: 0, offset: 0, limit: 10 });
  vi.spyOn(api, 'personMatches').mockResolvedValue({ items: [], total: 0, offset: 0, limit: 20 });
});
const row: CataloguePerson = {
  mention_id: 'mention-1',
  document_id: 'doc-1',
  page_id: 'page-1',
  current: true,
  text_version_id: 'text-1',
  extraction_version_id: 'extract-1',
  record: {
    record: {
      mention: {
        name: {
          value: 'Петров Иван',
          precision: 'exact',
          original: null,
          earliest: null,
          latest: null,
        },
        original_text: 'Петров Иван',
        source_refs: [],
      },
      facts: [
        { predicate: 'birth_date', value: { precision: 'approximate', value: '1860' } },
        { predicate: 'birth_place', value: { precision: 'exact', value: 'Тула' } },
      ],
    },
  },
  catalogue: { surname: 'петров', group: 'петров', has_confirmed_relations: true },
};
function Location() {
  const location = useLocation();
  return <output aria-label="URL">{location.pathname + location.search}</output>;
}
function setup(element = <Persons />, entry = '/persons') {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      {element}
      <Location />
    </MemoryRouter>,
  );
}
it('searches globally with all filters, groups, paginates and links to A-03 sections', async () => {
  const load = vi
    .spyOn(api, 'personCatalogue')
    .mockResolvedValue({ items: [row], total: 5001, offset: 0, limit: 20 });
  setup();
  expect(await screen.findByRole('link', { name: 'Петров Иван' })).toHaveAttribute(
    'href',
    '/persons/mention-1',
  );
  expect(screen.getByRole('link', { name: 'Генеалогический поиск' })).toHaveAttribute(
    'href',
    '/persons/search',
  );
  expect(screen.getByRole('link', { name: 'Генеалогическое дерево' })).toHaveAttribute(
    'href',
    '/tree?participant_id=mention-1',
  );
  expect(screen.getByRole('link', { name: 'Совпадения' })).toHaveAttribute(
    'href',
    '/persons/mention-1/matches',
  );
  expect(screen.getByText('Рождение:').parentElement).toHaveTextContent('1860');
  fireEvent.click(screen.getByRole('button', { name: 'Следующая страница' }));
  await waitFor(() => expect(load.mock.calls.at(-1)?.[0].get('offset')).toBe('20'));
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'Петров' } });
  fireEvent.change(screen.getByLabelText('Место рождения или проживания'), {
    target: { value: 'Тула' },
  });
  fireEvent.change(screen.getByLabelText('Период: с года'), { target: { value: '1800' } });
  fireEvent.change(screen.getByLabelText('Подтверждённые связи'), { target: { value: 'true' } });
  fireEvent.change(screen.getByLabelText('Группировка'), { target: { value: 'surname' } });
  fireEvent.click(screen.getByRole('button', { name: 'Найти' }));
  await waitFor(() => expect(load.mock.calls.at(-1)?.[0].get('place')).toBe('Тула'));
  const query = load.mock.calls.at(-1)![0];
  expect(Object.fromEntries(query)).toMatchObject({
    q: 'Петров',
    period_from: '1800',
    confirmed: 'true',
    group_by: 'surname',
    offset: '0',
    limit: '20',
  });
  expect(await screen.findByRole('heading', { name: 'петров' })).toBeVisible();
});
it('handles missing data, empty results and request errors with retry', async () => {
  const load = vi
    .spyOn(api, 'personCatalogue')
    .mockRejectedValueOnce(new ApiError(503))
    .mockResolvedValueOnce({ items: [], total: 0, limit: 20, offset: 0 });
  setup();
  expect(await screen.findByRole('alert')).toHaveTextContent('Сервис временно недоступен');
  fireEvent.click(screen.getByRole('button', { name: 'Повторить запрос' }));
  expect(await screen.findByText('В каталоге пока нет персон')).toBeVisible();
  expect(load).toHaveBeenCalledTimes(2);
});
it('cancels obsolete queries and ignores late responses', async () => {
  let resolveOld!: (value: {
    items: CataloguePerson[];
    total: number;
    limit: number;
    offset: number;
  }) => void;
  const load = vi
    .spyOn(api, 'personCatalogue')
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveOld = resolve;
        }),
    )
    .mockResolvedValue({ items: [], total: 0, limit: 20, offset: 0 });
  setup();
  await waitFor(() => expect(load).toHaveBeenCalledTimes(1));
  const signal = load.mock.calls[0][1]!;
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'Сидоров' } });
  fireEvent.click(screen.getByRole('button', { name: 'Найти' }));
  expect(await screen.findByText('Персоны не найдены')).toBeVisible();
  expect(signal.aborted).toBe(true);
  resolveOld({ items: [row], total: 1, limit: 20, offset: 0 });
  await waitFor(() => expect(screen.queryByText('Петров Иван')).not.toBeInTheDocument());
});
it('restores filters from URL and bounds malformed pagination', async () => {
  expect(
    catalogueParams(new URLSearchParams('offset=Infinity&group_by=__proto__')).get('offset'),
  ).toBe('0');
  expect(catalogueParams(new URLSearchParams('offset=-3')).get('offset')).toBe('0');
  vi.spyOn(api, 'personCatalogue').mockResolvedValue({
    items: [
      {
        ...row,
        record: {
          record: {
            mention: {
              ...row.record.record.mention,
              name: { ...row.record.record.mention.name, value: null, precision: 'unknown' },
            },
            facts: [],
          },
        },
      },
    ],
    total: 1,
    offset: 0,
    limit: 20,
  });
  setup(<Persons />, '/persons?q=Петров&place=Тула');
  expect(screen.getByRole('searchbox')).toHaveValue('Петров');
  expect(await screen.findByRole('link', { name: 'Имя не указано' })).toBeVisible();
  expect(screen.getAllByText('дата не указана')).toHaveLength(2);
});
it('shows saved matches including stale, rejected and explained candidates', async () => {
  vi.spyOn(api, 'personMatches').mockResolvedValue({
    items: [
      {
        id: 'm1',
        revision_id: 'r1',
        current: false,
        status: 'rejected',
        candidate: row,
        comparison: {
          score: 68,
          explanations: [{ description: 'Совпало имя' }],
          contradictions: [{ description: 'Разные даты' }],
        },
      },
    ],
    total: 1,
    limit: 20,
    offset: 0,
  });
  // MemoryRouter does not inject route parameters without a Route; empty id is intentional here.
  setup(<PersonMatches />);
  expect(await screen.findByText('Совпадение отклонено')).toBeVisible();
  expect(screen.getByText(/Результат устарел/)).toBeVisible();
  expect(screen.getByText(/68 из 100/)).toBeVisible();
  expect(screen.getByRole('link', { name: 'Сравнить и проверить совпадение' })).toHaveAttribute(
    'href',
    '/matches/m1',
  );
  fireEvent.click(screen.getByText('Основания и противоречия'));
  expect(screen.getByText('Разные даты')).toBeVisible();
});
it('sends an external request only after explicit source selection and submission', async () => {
  const internal = vi.spyOn(api, 'searchPersons').mockResolvedValue({
    items: [],
    total: 0,
    limit: 20,
    offset: 0,
    checked_candidates: 0,
    truncated: false,
    query_is_archive_record: false,
  });
  const external = vi.spyOn(api, 'openListSearch').mockRejectedValue(new ApiError(503));
  setup(<PersonSearch openList />, '/persons/search?name=Петров');
  await waitFor(() => expect(internal).toHaveBeenCalledOnce());
  fireEvent.change(screen.getByLabelText('Источник поиска'), { target: { value: 'all' } });
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'Иванов' } });
  expect(external).not.toHaveBeenCalled();
  expect(await screen.findByText('Результаты по запросу «Петров»')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Найти соответствия' }));
  await waitFor(() => expect(external).toHaveBeenCalledOnce());
  expect(external.mock.calls[0][0].criteria.text).toBe('Иванов');
  expect(await screen.findByText('Совпадения не найдены')).toBeVisible();
  expect(await screen.findByRole('link', { name: 'Перейти к поиску' })).toHaveAttribute(
    'target',
    '_blank',
  );
  expect(screen.getByRole('link', { name: 'Открыть карточку по ссылке' })).toBeVisible();
});

it('uses existing Backend matching only on an explicit submitted query and preserves bounds', async () => {
  const search = vi.spyOn(api, 'searchPersons').mockResolvedValue({
    items: [{ candidate: row, comparison: { score: 75 }, match_id: null }],
    total: 200,
    limit: 20,
    offset: 0,
    checked_candidates: 200,
    truncated: true,
    query_is_archive_record: false,
  });
  setup(<PersonSearch />, '/persons/search');
  expect(search).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText('Имя, фамилия или ФИО'), {
    target: { value: 'Петров Иван' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Найти соответствия' }));
  expect(await screen.findByText('Кандидат — тождество не установлено')).toBeVisible();
  expect(screen.getByText(/Поиск охватил часть записей/)).toBeVisible();
  expect(search.mock.calls[0][0]).toMatchObject({ name: 'Петров Иван', offset: 0, limit: 20 });
  fireEvent.click(screen.getByRole('button', { name: 'Найти соответствия' }));
  await waitFor(() => expect(search).toHaveBeenCalledTimes(2));
});
it('shows matching request errors and allows an explicit retry', async () => {
  const search = vi
    .spyOn(api, 'searchPersons')
    .mockRejectedValueOnce(new ApiError(403))
    .mockResolvedValue({
      items: [],
      total: 0,
      offset: 0,
      limit: 20,
      checked_candidates: 0,
      truncated: false,
      query_is_archive_record: false,
    });
  setup(<PersonSearch />, '/persons/search?name=Петров');
  expect(await screen.findByRole('alert')).toHaveTextContent('Недостаточно прав');
  fireEvent.click(screen.getByRole('button', { name: 'Повторить запрос' }));
  expect(await screen.findByText('Совпадения не найдены')).toBeVisible();
  expect(search).toHaveBeenCalledTimes(2);
});
it('handles empty saved matches without inventing candidates', async () => {
  vi.spyOn(api, 'personMatches').mockResolvedValue({ items: [], total: 0, offset: 0, limit: 20 });
  setup(<PersonMatches />);
  expect(await screen.findByText('Совпадений пока нет')).toBeVisible();
  expect(screen.queryByText('Петров Иван')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Следующая страница' })).toBeDisabled();
});

it('shows the source title instead of an internal identifier and resets submitted filters', async () => {
  vi.spyOn(api, 'personCatalogue').mockResolvedValue({
    items: [row],
    total: 1,
    offset: 0,
    limit: 20,
  });
  const source = vi
    .spyOn(api, 'document')
    .mockResolvedValue({ id: 'doc-1', title: 'Метрическая книга Тулы' } as Awaited<
      ReturnType<typeof api.document>
    >);
  setup(<Persons />, '/persons?q=Петров&place=Тула&offset=20');
  const title = await screen.findByRole('link', { name: 'Метрическая книга Тулы' });
  expect(title).toHaveAttribute('href', '/documents/doc-1');
  expect(source).toHaveBeenCalledWith('doc-1', expect.any(AbortSignal));
  expect(screen.queryByText(/· mention-1/)).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Обновить каталог' })).not.toBeInTheDocument();
  const reset = screen.getByRole('button', { name: 'Сбросить фильтры' });
  expect(reset).toHaveTextContent('');
  expect(reset.querySelector('use')).toHaveAttribute('href', '/icons.svg#reset-filters');
  fireEvent.click(reset);
  await waitFor(() => expect(screen.getByRole('searchbox')).toHaveValue(''));
  expect(screen.getByLabelText('Место рождения или проживания')).toHaveValue('');
  expect(screen.getByLabelText('URL')).toHaveTextContent('/persons');
});

it('keeps a usable source link when its title cannot be loaded and allows retry', async () => {
  vi.spyOn(api, 'personCatalogue').mockResolvedValue({
    items: [row],
    total: 1,
    offset: 0,
    limit: 20,
  });
  vi.spyOn(api, 'document')
    .mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValue({ id: 'doc-1', title: 'Газета' } as Awaited<
      ReturnType<typeof api.document>
    >);
  setup();
  fireEvent.click(await screen.findByRole('button', { name: 'Повторить загрузку названия' }));
  expect(await screen.findByRole('link', { name: 'Газета' })).toHaveAttribute(
    'href',
    '/documents/doc-1',
  );
  expect(screen.getByRole('link', { name: 'Открыть документ-источник' })).toHaveAttribute(
    'href',
    '/documents/doc-1?page_id=page-1',
  );
});
