import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { api } from '../src/api/client';
import type { OpenListCard, OpenListDecision, OpenListSearch } from '../src/api/openlist';
import { parseOpenListLookup } from '../src/api/openlist';
import type { MentionCard } from '../src/api/types';
import { OpenListWorkspace } from '../src/pages/OpenList';

afterEach(() => vi.restoreAllMocks());

it.each([
  ['https://ru.openlist.wiki/Иванов_Иван', '', { title: 'Иванов Иван' }],
  [
    'https://ru.openlist.wiki/index.php?title=Иванов_Иван&oldid=7',
    '',
    { title: 'Иванов Иван', revision_id: 7 },
  ],
  ['https://ru.openlist.wiki/?curid=42&oldid=7', '', { page_id: 42, revision_id: 7 }],
  ['42', '7', { page_id: 42, revision_id: 7 }],
  ['Иванов Иван', '', { title: 'Иванов Иван' }],
])('normalizes known card %s', (value, revision, expected) => {
  expect(parseOpenListLookup(value, revision)).toEqual(expected);
});

it.each([
  'http://ru.openlist.wiki/Name',
  'https://ru.openlist.wiki.evil.invalid/Name',
  'https://user@ru.openlist.wiki/Name',
  'https://@ru.openlist.wiki/Name',
  'https://ru.openlist.wiki:444/Name',
  'https://ru.openlist.wiki/Special:OlSearch',
  'https://ru.openlist.wiki/Служебная:OlSearch',
  'https://ru.openlist.wiki/api.php',
  'https://ru.openlist.wiki/?oldid=7',
  'https://ru.openlist.wiki/?curid=42&curid=43',
  'https://ru.openlist.wiki/Name?title=Other',
  'https://ru.openlist.wiki/Name?action=edit',
  'https://ru.openlist.wiki/%FF',
])('rejects unsafe or ambiguous lookup %s', (value) => {
  expect(() => parseOpenListLookup(value)).toThrow();
});

const card: OpenListCard = {
  fields: [],
  review_required: true,
  schema_version: 'b-04.4',
  sections: [],
  source_name: 'Открытый список',
  name_parts: { surname: 'Иванов', given_name: 'Иван' },
  classification: 'person',
  issues: [],
  record: {
    source: {
      page_id: 42,
      title: 'Иванов Иван',
      url: 'https://ru.openlist.wiki/Synthetic_42',
      provider: 'openlist',
      site: 'ru.openlist.wiki',
    },
    schema_version: 'b-04.1',
    content_format: 'wikitext',
    content_sha256: '0'.repeat(64),
    retrieved_at: '2026-11-27T00:00:00Z',
    review_required: true,
    revision_id: 7,
    limitations: [],
    content: '{{Формуляр|имя=Иван}}',
    assertions: [
      {
        id: 'a',
        predicate: 'birth_date',
        value: { value: '1900', precision: 'approximate' },
        contradicts_ids: ['b'],
      },
      {
        id: 'b',
        predicate: 'birth_date',
        value: { value: '1902', precision: 'exact' },
        contradicts_ids: ['a'],
      },
      {
        id: 'c',
        predicate: 'birth_place',
        value: { value: 'Казань', precision: 'exact' },
        contradicts_ids: [],
      },
      {
        id: 'd',
        predicate: 'occupation',
        value: { value: 'Учитель', precision: 'exact' },
        contradicts_ids: [],
      },
    ].map(({ value, ...fact }) => ({
      ...fact,
      quote: value.value,
      status: 'proposed',
      value: { ...value, precision: value.precision === 'approximate' ? 'approximate' : 'exact' },
    })),
  },
};

const local: MentionCard = {
  mention_id: 'local-1',
  record_id: 'record-1',
  document_id: 'doc-1',
  page_id: 'local-page',
  current: true,
  text_version_id: 'text-1',
  extraction_version_id: 'extract-1',
  record: {
    record: {
      mention: {
        name: {
          value: 'Иван Иванов',
          precision: 'exact',
          earliest: null,
          latest: null,
          original: null,
        },
        original_text: 'Иван Иванов из метрической книги',
        source_refs: [],
      },
      facts: [{ predicate: 'birth_date', value: { value: '1900', precision: 'exact' } }],
    },
  },
};

function setup(result: Partial<OpenListSearch> = {}, mention = '') {
  const query = vi.spyOn(api, 'openListSearch').mockResolvedValue({
    status: 'partial',
    limitations: ['Search page-call budget reached'],
    errors: [],
    items: [
      {
        extraction: card,
        relevance: {
          score: 82,
          positives: [
            { description: 'C-01 normalized spelling correspondence; identity unassessed' },
          ],
          negatives: [],
          uncertain: [],
          missing: [],
        },
      },
    ],
    ...result,
  } as OpenListSearch);
  render(
    <MemoryRouter initialEntries={['/persons/openlist' + mention]}>
      <OpenListWorkspace />
    </MemoryRouter>,
  );
  fireEvent.change(screen.getByLabelText('ФИО в «Открытом списке»'), {
    target: { value: 'Иванов Иван' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Найти в «Открытом списке»' }));
  return query;
}

it('renders candidate provenance, historical uncertainty and relevance from a partial search', async () => {
  const query = setup();
  const results = screen.getByRole('region', { name: 'Кандидаты из «Открытого списка»' });
  expect(await within(results).findByRole('heading', { name: 'Иванов Иван' })).toBeVisible();
  expect(within(results).getByText('Поиск выполнен частично.')).toBeVisible();
  expect(within(results).getByText(/1900.*Приблизительно/)).toBeVisible();
  expect(within(results).getByText('Учитель')).toBeVisible();
  expect(within(results).getByText('Казань')).toBeVisible();
  expect(within(results).getAllByText(/Противоречивое сведение/)).toHaveLength(2);
  expect(within(results).getByText('Дата смерти').nextElementSibling).toHaveTextContent(
    'Не указано',
  );
  expect(within(results).getByText('Релевантность запросу: 82 из 100')).toBeVisible();
  expect(
    within(results).getByText('Совпало нормализованное написание имени. Тождество не установлено.'),
  ).toBeInTheDocument();
  expect(within(results).getByRole('link', { name: 'Оригинальная карточка' })).toHaveAttribute(
    'href',
    card.record.source.url,
  );
  expect(query.mock.calls[0][0].criteria.text).toBe('Иванов Иван');
});

it('explains disabled upstream search without displaying an empty-result or raw error', async () => {
  setup({
    status: 'failed',
    items: [],
    limitations: ['Retrieval failed; remaining source reads were stopped'],
    errors: [
      {
        stage: 'retrieval',
        error: {
          schema_version: 'b-04.1',
          code: 'api_error',
          message: 'RAW upstream failure',
          upstream_code: 'search-text-disabled',
          retryable: false,
        },
      },
    ],
  });
  expect(
    await screen.findByText(/Стандартный программный поиск отключён источником/),
  ).toBeVisible();
  expect(screen.getByRole('link', { name: 'Перейти к поиску' })).toHaveAttribute(
    'href',
    'https://ru.openlist.wiki/Special:OlSearch?olsearch-advform=1',
  );
  expect(screen.getByRole('link', { name: 'Открыть карточку по ссылке' })).toBeVisible();
  expect(screen.queryByText('В пределах поиска записи не найдены.')).not.toBeInTheDocument();
  expect(screen.queryByText('RAW upstream failure')).not.toBeInTheDocument();
});

it('opens the exact external revision, compares it with the local mention and saves a decision', async () => {
  vi.spyOn(api, 'mention').mockResolvedValue(local);
  const source = vi.spyOn(api, 'openListCard').mockResolvedValue(card);
  const history = vi
    .spyOn(api, 'openListDecisions')
    .mockResolvedValue({ items: [], has_more: false });
  const save = vi
    .spyOn(api, 'decideOpenList')
    .mockResolvedValue({ status: 'confirmed' } as OpenListDecision);
  setup({}, '?mention=local-1');
  fireEvent.click(await screen.findByRole('button', { name: 'Открыть карточку' }));
  const comparison = screen.getByRole('region', { name: 'Сравнение записей' });
  expect(await within(comparison).findByText('Иван Иванов из метрической книги')).toBeVisible();
  expect(source.mock.calls[0][0]).toEqual({ page_id: 42, revision_id: 7 });
  const confirm = await within(comparison).findByRole('button', { name: 'Подтвердить совпадение' });
  await waitFor(() => expect(confirm).toBeEnabled());
  expect(save).not.toHaveBeenCalled();
  fireEvent.click(confirm);
  await waitFor(() => expect(save).toHaveBeenCalledOnce());
  expect(save.mock.calls[0][0]).toMatchObject({
    mention_id: 'local-1',
    local_record_id: 'record-1',
    external_page_id: 42,
    revision_id: 7,
    status: 'confirmed',
    previous_id: null,
    request_id: expect.any(String),
  });
  expect(await within(comparison).findByText(/Решение сохранено/)).toBeVisible();
  expect(history.mock.calls.some(([mention, , page]) => mention === 'local-1' && page === 42)).toBe(
    true,
  );
});

it('opens a known title without search and pins the returned revision for comparison', async () => {
  vi.spyOn(api, 'mention').mockResolvedValue(local);
  const search = vi.spyOn(api, 'openListSearch');
  const source = vi.spyOn(api, 'openListCard').mockResolvedValue(card);
  vi.spyOn(api, 'openListDecisions').mockResolvedValue({ items: [], has_more: false });
  const save = vi
    .spyOn(api, 'decideOpenList')
    .mockResolvedValue({ status: 'confirmed' } as OpenListDecision);
  render(
    <MemoryRouter initialEntries={['/persons/openlist?mention=local-1']}>
      <OpenListWorkspace />
    </MemoryRouter>,
  );
  fireEvent.change(screen.getByLabelText('URL, название или page_id'), {
    target: { value: 'https://ru.openlist.wiki/Иванов_Иван' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Загрузить карточку' }));
  expect(await screen.findByText('Иван Иванов из метрической книги')).toBeVisible();
  expect(source.mock.calls[0][0]).toEqual({ title: 'Иванов Иван' });
  expect(search).not.toHaveBeenCalled();
  const confirm = await screen.findByRole('button', { name: 'Подтвердить совпадение' });
  await waitFor(() => expect(confirm).toBeEnabled());
  fireEvent.click(confirm);
  await waitFor(() => expect(save).toHaveBeenCalledOnce());
  expect(save.mock.calls[0][0]).toMatchObject({ external_page_id: 42, revision_id: 7 });
});

it('retains the archived comparison after checking a different live revision', async () => {
  const archived: OpenListCard = {
    ...card,
    record: {
      ...card.record,
      revision_id: 6,
      provenance_details: {
        mode: 'snapshot',
        revision_url: 'https://ru.openlist.wiki/index.php?curid=42&oldid=6',
        license_status: 'unverified_snapshot',
        transformations: [],
        snapshot: {
          snapshot_id: 'archive-one',
          captured_at: '2023-03-01T00:00:00Z',
          archive_sha256: 'a'.repeat(64),
        },
      },
    },
  };
  const live: OpenListCard = {
    ...card,
    record: {
      ...card.record,
      content_sha256: 'b'.repeat(64),
      provenance_details: {
        mode: 'live',
        revision_url: 'https://ru.openlist.wiki/index.php?curid=42&oldid=7',
        license_status: 'site_text_terms',
        transformations: [],
      },
    },
  };
  vi.spyOn(api, 'mention').mockResolvedValue(local);
  const lookup = vi
    .spyOn(api, 'openListCard')
    .mockResolvedValueOnce(archived)
    .mockResolvedValueOnce(live);
  vi.spyOn(api, 'openListDecisions').mockResolvedValue({ items: [], has_more: false });
  const save = vi
    .spyOn(api, 'decideOpenList')
    .mockResolvedValue({ status: 'confirmed' } as OpenListDecision);
  render(
    <MemoryRouter initialEntries={['/persons/openlist?mention=local-1']}>
      <OpenListWorkspace />
    </MemoryRouter>,
  );
  fireEvent.change(screen.getByLabelText('URL, название или page_id'), { target: { value: '42' } });
  fireEvent.click(screen.getByRole('button', { name: 'Загрузить карточку' }));
  expect(await screen.findByText(/Архивный снимок от 2023-03-01/)).toBeVisible();
  expect(lookup).toHaveBeenCalledOnce();
  fireEvent.click(screen.getByRole('button', { name: 'Проверить текущую редакцию' }));
  expect(await screen.findByText(/Текущая редакция источника отличается/)).toBeVisible();
  expect(lookup.mock.calls[1][0]).toEqual({ page_id: 42 });
  const confirm = screen.getByRole('button', { name: 'Подтвердить совпадение' });
  await waitFor(() => expect(confirm).toBeEnabled());
  fireEvent.click(confirm);
  await waitFor(() => expect(save).toHaveBeenCalledOnce());
  expect(save.mock.calls[0][0]).toMatchObject({
    external_page_id: 42,
    revision_id: 6,
    snapshot_id: 'archive-one',
    content_sha256: archived.record.content_sha256,
  });
});
