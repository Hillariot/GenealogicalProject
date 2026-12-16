import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { api, ApiError } from '../src/api/client';
import type { User } from '../src/api/types';
import { AppRoutes } from '../src/App';
import { DraftGuardProvider } from '../src/navigation/DraftGuard';
import { researcher, viewer } from './fixtures';
import { multipage } from './ocr-fixtures';
import { row, card } from './relationship-fixtures';
vi.mock('../src/pages/Tree', () => ({ TreePage: () => null }));
let user: User = researcher;
vi.mock('../src/auth/AuthProvider', () => ({
  useAuth: () => ({ user, notice: '', logout: vi.fn() }),
}));
const empty = { items: [], total: 0, limit: 20, offset: 0, publication_threshold: 35 };
beforeEach(() => {
  user = researcher;
  vi.spyOn(api, 'relationships').mockResolvedValue({ ...empty, items: [row], total: 1 });
  vi.spyOn(api, 'document').mockResolvedValue(multipage);
  vi.spyOn(api, 'mention').mockImplementation(async (id) => card(id));
  vi.spyOn(api, 'mentions').mockResolvedValue({
    items: [card('m1'), card('m2')],
    total: 2,
    limit: 20,
    offset: 0,
  });
  vi.spyOn(api, 'manualRelation').mockResolvedValue({
    ...row,
    origin: 'manual',
    status: 'confirmed',
    confidence_percent: null,
    result: { assertion: 'Проверено' },
  });
  vi.spyOn(api, 'indexMentions').mockResolvedValue({ complete: true, next_after_page_id: null });
});
afterEach(() => vi.restoreAllMocks());
function mount(path = '/relationships') {
  const router = createMemoryRouter(
    [
      {
        path: '*',
        element: (
          <DraftGuardProvider>
            <AppRoutes />
          </DraftGuardProvider>
        ),
      },
    ],
    { initialEntries: [path] },
  );
  return { router, ...render(<RouterProvider router={router} />) };
}
async function openForm() {
  fireEvent.click(screen.getByRole('button', { name: 'Добавить связь' }));
  await waitFor(() => expect(screen.getByLabelText('Родитель')).toBeEnabled());
  return screen.getByRole('form', { name: 'Добавление родственной связи' });
}
async function chooseParents() {
  fireEvent.change(screen.getByLabelText('Родитель'), { target: { value: 'm1' } });
  fireEvent.change(screen.getByLabelText('Ребёнок'), { target: { value: 'm2' } });
}
it('keeps review status and explicit contradictions independent from confidence', async () => {
  vi.mocked(api.relationships).mockResolvedValue({
    ...empty,
    total: 1,
    items: [
      { ...row, status: 'proposed', confidence_percent: 99, evidence: [{ contradictory: true }] },
    ],
  });
  mount();
  expect(await screen.findByText('Предположение — требует проверки')).toBeVisible();
  expect(screen.getByText('Есть противоречия — проверьте основания')).toBeVisible();
  expect(
    within(
      screen.getByText('Есть противоречия — проверьте основания').closest('article')!,
    ).queryByText('Подтверждено исследователем'),
  ).not.toBeInTheDocument();
  expect(screen.getByText('Автоматическое предложение · Оценка алгоритма: 99%')).toBeVisible();
});
it('marks warnings as warnings without fabricating a contradiction flag', async () => {
  vi.mocked(api.relationships).mockResolvedValue({
    ...empty,
    total: 1,
    items: [{ ...row, result: { ...row.result, warnings: ['Требуется проверка'] } }],
  });
  mount();
  expect(await screen.findByText('Есть замечания к связи')).toBeVisible();
  expect(screen.queryByText('Есть противоречия — проверьте основания')).not.toBeInTheDocument();
});
it('uses ordinary filters first, opens saved extra filters and supports all review states', async () => {
  mount('/relationships?participant_id=m1&sort=confidence_desc&offset=20');
  expect(screen.getByText(/Дополнительные параметры/).closest('details')).toHaveAttribute('open');
  fireEvent.change(screen.getByLabelText('Статус'), { target: { value: 'all' } });
  await waitFor(() =>
    expect(api.relationships).toHaveBeenLastCalledWith(
      expect.any(URLSearchParams),
      expect.any(AbortSignal),
    ),
  );
  const query = vi.mocked(api.relationships).mock.calls.at(-1)![0];
  expect(Object.fromEntries(query)).toMatchObject({
    participant_id: 'm1',
    include_rejected: 'true',
    offset: '0',
  });
  expect(query.has('status')).toBe(false);
  expect(screen.queryByLabelText(/ID участника/)).not.toBeInTheDocument();
});
it('keeps selected occurrences and all optional data when switching modes and cites the chosen page', async () => {
  mount();
  const form = await openForm();
  await chooseParents();
  fireEvent.change(screen.getByLabelText('Основание связи / известный источник *'), {
    target: { value: 'Иван назван сыном Петра в книге' },
  });
  fireEvent.change(screen.getByLabelText('Страница документа-источника'), {
    target: { value: 'page-1' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Расширенный режим' }));
  fireEvent.change(screen.getByLabelText('Происхождение родительства'), {
    target: { value: 'biological' },
  });
  fireEvent.change(screen.getByLabelText('Комментарий'), {
    target: { value: 'Фонд 57, сверено с листом' },
  });
  fireEvent.change(screen.getByLabelText('Дата или период исходной записи (в комментарии)'), {
    target: { value: 'около 1860' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Простой режим' }));
  expect(screen.getByLabelText('Родитель')).toHaveValue('m1');
  expect(screen.getByLabelText('Ребёнок')).toHaveValue('m2');
  expect(screen.getByLabelText('Страница документа-источника')).toHaveValue('page-1');
  expect(screen.getByLabelText('Комментарий')).not.toBeVisible();
  fireEvent.submit(form);
  expect(await screen.findByText('Связь сохранена. Открыть')).toBeVisible();
  expect(api.manualRelation).toHaveBeenCalledWith(
    expect.objectContaining({
      subject_mention_id: 'm1',
      object_mention_id: 'm2',
      source_page_id: 'page-1',
      assertion: 'Иван назван сыном Петра в книге',
      comment: 'Фонд 57, сверено с листом\nДата/период исходной записи: около 1860',
      relationship: expect.objectContaining({ kind: 'parent', parentage: 'biological' }),
    }),
    expect.any(AbortSignal),
  );
});
it('requires both participants and an assertion even in simple mode', async () => {
  mount();
  const form = await openForm();
  fireEvent.submit(form);
  expect(await screen.findByRole('alert')).toHaveTextContent('Выберите обоих участников');
  expect(form.querySelector('#manual-subject-search')).toHaveFocus();
  await chooseParents();
  fireEvent.submit(form);
  expect(screen.getByRole('alert')).toHaveTextContent('Укажите основание связи');
  expect(screen.getByLabelText('Основание связи / известный источник *')).toHaveFocus();
  expect(api.manualRelation).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText('Основание связи / известный источник *'), {
    target: { value: 'Основание' },
  });
  fireEvent.submit(form);
  await screen.findByText('Связь сохранена. Открыть');
  fireEvent.submit(form);
  expect(screen.queryByText('Связь сохранена. Открыть')).not.toBeInTheDocument();
});
it('does not select or merge equal names and blocks a relation to the same established person', async () => {
  const a = { ...card('m1'), person_id: 'person-1' };
  const b = { ...card('m2'), person_id: 'person-1', record: a.record };
  vi.mocked(api.mentions).mockResolvedValue({ items: [a, b], total: 2, offset: 0, limit: 20 });
  mount();
  const form = await openForm();
  await chooseParents();
  expect(screen.getAllByText('Выбрано: Пётр')).toHaveLength(2);
  fireEvent.change(screen.getByLabelText('Основание связи / известный источник *'), {
    target: { value: 'Основание' },
  });
  fireEvent.submit(form);
  expect(await screen.findByRole('alert')).toHaveTextContent('одной установленной личности');
  expect(api.manualRelation).not.toHaveBeenCalled();
});
it('keeps equal-name occurrences separate when they have no shared established identity', async () => {
  const a = card('m1');
  const b = { ...card('m2'), record: a.record };
  vi.mocked(api.mentions).mockResolvedValue({ items: [a, b], total: 2, offset: 0, limit: 20 });
  mount();
  const form = await openForm();
  await chooseParents();
  fireEvent.change(screen.getByLabelText('Основание связи / известный источник *'), {
    target: { value: 'Два разных человека в документе' },
  });
  fireEvent.submit(form);
  await screen.findByText('Связь сохранена. Открыть');
  expect(vi.mocked(api.manualRelation).mock.calls[0][0]).toMatchObject({
    subject_mention_id: 'm1',
    object_mention_id: 'm2',
  });
});
it('preserves form values and request ID on a retry and shows server validation failures', async () => {
  vi.mocked(api.manualRelation)
    .mockRejectedValueOnce(new ApiError(422))
    .mockResolvedValue({ ...row, origin: 'manual' });
  mount();
  const form = await openForm();
  await chooseParents();
  fireEvent.change(screen.getByLabelText('Основание связи / известный источник *'), {
    target: { value: 'Основание сохраняется' },
  });
  fireEvent.submit(form);
  expect(await screen.findByRole('alert')).toHaveTextContent('Сервер не принял сведения');
  expect(screen.getByLabelText('Родитель')).toHaveValue('m1');
  expect(screen.getByLabelText('Основание связи / известный источник *')).toHaveValue(
    'Основание сохраняется',
  );
  fireEvent.submit(form);
  await screen.findByText('Связь сохранена. Открыть');
  expect(vi.mocked(api.manualRelation).mock.calls[0][0].request_id).toBe(
    vi.mocked(api.manualRelation).mock.calls[1][0].request_id,
  );
});
it('reveals an incomplete optional marriage period before sending, preserving both modes', async () => {
  mount();
  const form = await openForm();
  await chooseParents();
  fireEvent.change(screen.getByLabelText('Тип родственной связи *'), {
    target: { value: 'spouse' },
  });
  fireEvent.change(screen.getByLabelText('Основание связи / известный источник *'), {
    target: { value: 'Запись о браке' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Расширенный режим' }));
  fireEvent.change(screen.getByLabelText('Дата брака / начало периода'), {
    target: { value: '1860' },
  });
  fireEvent.change(screen.getByLabelText('Точность даты'), { target: { value: 'range' } });
  fireEvent.click(screen.getByRole('button', { name: 'Простой режим' }));
  fireEvent.submit(form);
  expect(await screen.findByRole('alert')).toHaveTextContent('обе границы');
  expect(screen.getByLabelText('Конец периода')).toBeVisible();
  expect(screen.getByLabelText('Конец периода')).toHaveFocus();
  expect(api.manualRelation).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText('Конец периода'), { target: { value: '1865' } });
  fireEvent.submit(form);
  await screen.findByText('Связь сохранена. Открыть');
  expect(vi.mocked(api.manualRelation).mock.calls[0][0].relationship).toMatchObject({
    kind: 'spouse',
    date: { precision: 'range', earliest: '1860', latest: '1865' },
  });
});
it('shows missing people, a name miss and loading errors separately inside a picker', async () => {
  vi.mocked(api.mentions).mockImplementation(async (q) => {
    if (q === 'ошибка') throw new ApiError(503);
    return { items: [], total: 0, limit: 20, offset: 0 };
  });
  mount();
  await openForm();
  const picker = screen.getByLabelText('Родитель').closest('fieldset')!;
  expect(within(picker).getByText(/Доступных записей о людях пока нет/)).toBeVisible();
  fireEvent.change(within(picker).getByRole('searchbox'), { target: { value: 'неизвестный' } });
  expect(await within(picker).findByText(/По этому имени ничего не найдено/)).toBeVisible();
  fireEvent.change(within(picker).getByRole('searchbox'), { target: { value: 'ошибка' } });
  expect(await within(picker).findByRole('alert')).toHaveTextContent('Сервис временно недоступен');
  expect(within(picker).queryByText(/По этому имени ничего не найдено/)).not.toBeInTheDocument();
});
it('distinguishes hidden relationships, a truly empty accessible set and filter misses', async () => {
  vi.mocked(api.relationships).mockImplementation(async (q) =>
    q.get('include_low_confidence') === 'true' ? { ...empty, total: 1, items: [row] } : empty,
  );
  const view = mount();
  expect(await screen.findByText('Связи скрыты настройками просмотра')).toBeVisible();
  expect(screen.queryByText('Родственных связей пока нет')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Показать все доступные связи' }));
  expect(await screen.findByText('Предположение — требует проверки')).toBeVisible();
  view.unmount();
  vi.mocked(api.relationships).mockResolvedValue(empty);
  const next = mount();
  expect(await screen.findByText('Родственных связей пока нет')).toBeVisible();
  next.unmount();
  mount('/relationships?q=нет');
  expect(await screen.findByText('Связи не найдены')).toBeVisible();
});
it('keeps a failed list load distinct from no data and hides researcher controls from viewers', async () => {
  user = viewer;
  vi.mocked(api.relationships).mockRejectedValue(new ApiError(403));
  mount();
  expect(await screen.findByRole('alert')).toHaveTextContent('Недостаточно прав');
  expect(screen.queryByText('Родственных связей пока нет')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Добавить связь' })).not.toBeInTheDocument();
  expect(screen.queryByText('Добавить связь вручную')).not.toBeInTheDocument();
  expect(api.manualRelation).not.toHaveBeenCalled();
});
it('supports searching and selecting a participant from the keyboard', async () => {
  mount();
  await openForm();
  const field = screen.getByLabelText('Родитель').closest('fieldset')!;
  const keyboard = userEvent.setup();
  await keyboard.click(within(field).getByRole('searchbox'));
  await keyboard.type(within(field).getByRole('searchbox'), 'Пётр');
  await waitFor(() =>
    expect(api.mentions).toHaveBeenCalledWith('Пётр', 0, expect.any(AbortSignal)),
  );
  await waitFor(() => expect(screen.getByLabelText('Родитель')).toBeEnabled());
  await keyboard.tab();
  expect(screen.getByLabelText('Родитель')).toHaveFocus();
  await keyboard.selectOptions(screen.getByLabelText('Родитель'), 'm1');
  expect(within(field).getByText('Выбрано: Пётр')).toBeVisible();
});
