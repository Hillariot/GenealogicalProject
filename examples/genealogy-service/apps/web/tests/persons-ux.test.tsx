import userEvent from '@testing-library/user-event';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { api, ApiError } from '../src/api/client';
import type { CataloguePerson } from '../src/api/persons';
import { Persons } from '../src/pages/Persons';
import { PersonSearch } from '../src/pages/PersonSearch';
import { PersonResult, Pagination } from '../src/persons/PersonResult';

const empty = { items: [], total: 0, offset: 0, limit: 20 };
const row: CataloguePerson = {
  mention_id: 'm/1',
  document_id: 'd/1',
  page_id: 'p/2',
  current: true,
  text_version_id: 't1',
  extraction_version_id: 'e1',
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
        original_text: 'Иванъ Петровъ упомянут в документе.',
        source_refs: [],
      },
      facts: [],
    },
  },
  catalogue: { surname: 'петров', group: 'петров', has_confirmed_relations: false },
};
beforeEach(() => {
  vi.spyOn(api, 'personCatalogue').mockResolvedValue(empty);
  vi.spyOn(api, 'personMatches').mockResolvedValue(empty);
  vi.spyOn(api, 'documents').mockResolvedValue({ ...empty, limit: 10 });
  vi.spyOn(api, 'document').mockResolvedValue({
    title: 'Метрическая книга',
    pages: [{ id: 'p/2', page_number: 7, archive_sheet: '3 об.' }],
    archive_reference: null,
  } as Awaited<ReturnType<typeof api.document>>);
});
afterEach(() => vi.restoreAllMocks());
function show(element = <Persons />, entry = '/persons') {
  return render(<MemoryRouter initialEntries={[entry]}>{element}</MemoryRouter>);
}
it('keeps name search primary, expands active advanced filters and preserves their API semantics', async () => {
  show(<Persons />, '/persons?surname=Петров&confirmed=false&document_id=doc-7&group_by=place');
  const search = screen.getByRole('searchbox', { name: 'Имя, фамилия или ФИО' });
  expect(search).toHaveAccessibleDescription(/часть имени/);
  const advanced = screen.getByText(/Дополнительные параметры/).closest('details')!;
  expect(advanced).toHaveAttribute('open');
  fireEvent.change(search, { target: { value: 'Иванъ' } });
  fireEvent.change(screen.getByLabelText('Место рождения или проживания'), {
    target: { value: 'Тула' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Найти' }));
  await waitFor(() =>
    expect(Object.fromEntries(vi.mocked(api.personCatalogue).mock.calls.at(-1)![0])).toMatchObject({
      q: 'Иванъ',
      surname: 'Петров',
      confirmed: 'false',
      document_id: 'doc-7',
      group_by: 'place',
      place: 'Тула',
      offset: '0',
    }),
  );
  expect(api.documents).not.toHaveBeenCalled();
});
it('resets unsaved values even on the initial URL and repeats the same explicit search', async () => {
  show();
  await screen.findByText('В каталоге пока нет персон');
  expect(screen.getByText('Дополнительные параметры').closest('details')).not.toHaveAttribute(
    'open',
  );
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'Не отправлено' } });
  fireEvent.click(screen.getByRole('button', { name: 'Сбросить фильтры' }));
  expect(screen.getByRole('searchbox')).toHaveValue('');
  fireEvent.click(screen.getByRole('button', { name: 'Найти' }));
  await waitFor(() => expect(api.personCatalogue).toHaveBeenCalledTimes(2));
});
it('distinguishes no documents, documents without catalogued people, no matches and load failures', async () => {
  const view = show(<Persons canUpload />);
  expect(await screen.findByText('Вам пока не доступны загруженные документы.')).toBeVisible();
  expect(screen.getByRole('link', { name: 'Загрузить документы' })).toHaveAttribute(
    'href',
    '/documents/new',
  );
  view.unmount();
  vi.mocked(api.documents).mockResolvedValue({ ...empty, total: 3, limit: 10 });
  const second = show();
  expect(await screen.findByText(/Доступные документы: 3/)).toBeVisible();
  expect(screen.getByText(/нельзя определить, завершена ли обработка/)).toBeVisible();
  expect(screen.queryByRole('link', { name: 'Загрузить документы' })).not.toBeInTheDocument();
  second.unmount();
  const third = show(<Persons />, '/persons?q=Петров');
  expect(await screen.findByRole('heading', { name: 'Персоны не найдены' })).toBeVisible();
  expect(screen.queryByText('В каталоге пока нет персон')).not.toBeInTheDocument();
  third.unmount();
  vi.mocked(api.personCatalogue).mockRejectedValue(new ApiError(503));
  show();
  expect(await screen.findByRole('alert')).toHaveTextContent('Сервис временно недоступен');
  expect(screen.queryByText('В каталоге пока нет персон')).not.toBeInTheDocument();
});
it('does not turn a failed document check into an empty database', async () => {
  vi.mocked(api.documents)
    .mockRejectedValueOnce(new ApiError(403))
    .mockResolvedValue({ ...empty, limit: 10 });
  show();
  expect(await screen.findByRole('alert')).toHaveTextContent('Недостаточно прав');
  expect(screen.queryByText('Вам пока не доступны загруженные документы.')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Повторить запрос' }));
  expect(await screen.findByText('Вам пока не доступны загруженные документы.')).toBeVisible();
});
it('groups large result pages without merging equal names and allows native collapsing', async () => {
  vi.mocked(api.personCatalogue).mockResolvedValue({
    ...empty,
    total: 80,
    items: [
      row,
      { ...row, mention_id: 'm2', catalogue: { ...row.catalogue, group: 'сидоров' } },
      { ...row, mention_id: 'm3' },
    ],
  });
  show();
  const group = (await screen.findByRole('heading', { name: 'петров' })).closest('details')!;
  expect(group).toHaveAttribute('open');
  expect(group.querySelectorAll('article')).toHaveLength(2);
  const other = screen.getByRole('heading', { name: 'сидоров' }).closest('details')!;
  expect(other).not.toHaveAttribute('open');
  fireEvent.click(other.querySelector('summary')!);
  expect(other).toHaveAttribute('open');
  expect(screen.getAllByRole('link', { name: 'Петров Иван' })).toHaveLength(3);
});
it('shows only supplied identity, contradiction and match states; links to the exact source page', async () => {
  const linked = {
    ...row,
    person_id: 'person-1',
    current: false,
    record: {
      record: {
        ...row.record.record,
        facts: [
          {
            predicate: 'birth_date',
            value: { value: '1860', precision: 'approximate' },
            contradicts_ids: ['fact-other'],
          },
          { predicate: 'death_place', value: { value: 'Тула', precision: 'exact' } },
        ],
      },
    },
  };
  vi.mocked(api.personCatalogue).mockResolvedValue({ ...empty, total: 1, items: [linked] });
  vi.mocked(api.personMatches).mockResolvedValue({
    ...empty,
    total: 2,
    items: [
      {
        id: 'match-1',
        status: 'proposed',
        current: true,
        revision_id: 'r1',
        candidate: row,
        comparison: { score: 60, contradictions: [{ description: 'Разные даты' }] },
      },
      {
        id: 'match-2',
        status: 'confirmed',
        current: true,
        revision_id: 'r2',
        candidate: row,
        comparison: { score: 80 },
      },
    ],
  });
  show();
  expect(await screen.findByText('Упоминание установленной личности')).toBeVisible();
  expect(screen.getByText('Есть противоречивые сведения')).toBeVisible();
  expect(await screen.findByText('Возможное совпадение — нужна проверка')).toBeVisible();
  expect(screen.getByText('Есть подтверждённое совпадение')).toBeVisible();
  expect(screen.getByText(/само по себе не объединяет/)).toBeVisible();
  expect(screen.getByText(/Приблизительно: 1860/)).toBeVisible();
  expect(await screen.findByText(/Страница 7/)).toHaveTextContent('лист 3 об.');
  expect(screen.getByRole('link', { name: 'Открыть документ-источник' })).toHaveAttribute(
    'href',
    '/documents/d%2F1?page_id=p%2F2',
  );
  expect(screen.getByText('Место смерти').parentElement).toHaveTextContent('Тула');
  expect(screen.getByText('Смерть:').parentElement).toHaveTextContent('дата не указана');
});
it('keeps unknown dates and identities explicit and supports source-free metadata errors', async () => {
  vi.mocked(api.document).mockRejectedValue(new ApiError(404));
  show(<PersonResult row={row} />);
  expect(screen.getByText('Упоминание в источнике')).toBeVisible();
  expect(screen.queryByText('Упоминание установленной личности')).not.toBeInTheDocument();
  expect(screen.getAllByText('дата не указана')).toHaveLength(2);
  expect(await screen.findByRole('button', { name: 'Повторить загрузку названия' })).toBeVisible();
  expect(screen.getByRole('link', { name: 'Открыть документ-источник' })).toHaveAttribute(
    'href',
    '/documents/d%2F1?page_id=p%2F2',
  );
});
it('does not claim absence of matches when match metadata fails', async () => {
  vi.mocked(api.personCatalogue).mockResolvedValue({ ...empty, total: 1, items: [row] });
  vi.mocked(api.personMatches).mockRejectedValueOnce(new ApiError(503)).mockResolvedValue(empty);
  show();
  fireEvent.click(await screen.findByRole('button', { name: 'Повторить загрузку совпадений' }));
  await waitFor(() => expect(api.personMatches).toHaveBeenCalledTimes(2));
  expect(screen.queryByText('Возможное совпадение — нужна проверка')).not.toBeInTheDocument();
});
it('preserves matching with optional birthplace and avoids internal Backend wording', async () => {
  vi.spyOn(api, 'searchPersons').mockResolvedValue({
    ...empty,
    checked_candidates: 0,
    truncated: false,
    query_is_archive_record: false,
  });
  show(<PersonSearch />, '/persons/search?name=Иванъ&place=Тула');
  expect(screen.getByLabelText('Имя, фамилия или ФИО')).toHaveValue('Иванъ');
  expect(screen.getByLabelText('Известное место рождения')).toBeVisible();
  await screen.findByText('Совпадения не найдены');
  expect(api.searchPersons).toHaveBeenCalledWith(
    expect.objectContaining({
      name: 'Иванъ',
      facts: [{ predicate: 'birth_place', value: { value: 'Тула', precision: 'exact' } }],
    }),
    expect.any(AbortSignal),
  );
  expect(screen.queryByText(/Backend/)).not.toBeInTheDocument();
});
it('does not display an inverted page interval after records disappear', () => {
  show(<Pagination offset={40} total={22} count={0} loading={false} onPage={() => {}} />);
  expect(screen.getByText('На странице нет записей (всего 22)')).toBeVisible();
});

it('submits name search with Enter, focuses results and reaches the advanced disclosure with Tab', async () => {
  show();
  await screen.findByText('В каталоге пока нет персон');
  const user = userEvent.setup();
  await user.click(screen.getByRole('searchbox'));
  await user.type(screen.getByRole('searchbox'), 'Петров{Enter}');
  await screen.findByRole('heading', { name: 'Персоны не найдены' });
  expect(screen.getByRole('heading', { name: 'Результаты поиска' })).toHaveFocus();
  await user.click(screen.getByRole('searchbox'));
  await user.tab();
  expect(screen.getByLabelText('Место рождения или проживания')).toHaveFocus();
  await user.tab();
  await user.tab();
  await user.tab();
  expect(screen.getByText('Дополнительные параметры')).toHaveFocus();
  expect(screen.getByText('Дополнительные параметры').closest('details')).not.toHaveAttribute(
    'open',
  );
});
