import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { api, ApiError } from '../src/api/client';
import type { MentionCard } from '../src/api/types';
import type { MatchDetail } from '../src/api/matches';
import { MentionPage } from '../src/pages/Mention';
import { MatchPage } from '../src/pages/Match';
import { researcher, viewer } from './fixtures';
let user = researcher;
vi.mock('../src/auth/AuthProvider', () => ({ useAuth: () => ({ user }) }));
const card: MentionCard = {
  mention_id: 'm1',
  document_id: 'doc',
  page_id: 'page',
  current: true,
  text_version_id: 'ocr',
  extraction_version_id: 'ext',
  record: {
    record: {
      mention: {
        name: { value: 'Иван Петров', precision: 'exact' },
        original_text: 'Запись о рождении',
        source_refs: [],
      },
      facts: [
        {
          id: 'f1',
          predicate: 'birth_date',
          value: { value: '1850', precision: 'approximate' },
          basis: 'Возраст в записи',
          source_refs: [],
        },
        {
          id: 'f2',
          predicate: 'birth_date',
          value: { value: '1851', precision: 'exact' },
          contradicts_ids: ['f1'],
          source_refs: [],
        },
        {
          id: 'f3',
          predicate: 'occupation',
          value: { value: 'Кузнец', precision: 'exact' },
          source_refs: [],
        },
      ],
    },
  },
};
const match: MatchDetail = {
  id: 'match1',
  status: 'proposed',
  revision_id: 'rev1',
  current: true,
  comparison: { score: 72, explanations: [{ description: 'Совпало имя', impact: 12 }] },
  left: card,
  right: { ...card, mention_id: 'm2' },
  merge_performed: false,
};
function mount(path = '/mentions/m1') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/mentions/:id" element={<MentionPage />} />
        <Route path="/matches/:id" element={<MatchPage />} />
      </Routes>
    </MemoryRouter>,
  );
}
beforeEach(() => {
  user = researcher;
  vi.spyOn(api, 'mention').mockResolvedValue(card);
  vi.spyOn(api, 'relationships').mockResolvedValue({
    items: [],
    total: 0,
    offset: 0,
    limit: 20,
    publication_threshold: 35,
  });
  vi.spyOn(api, 'matches').mockResolvedValue({
    items: [{ ...match, candidate: match.right }],
    total: 1,
    offset: 0,
    limit: 20,
  });
  vi.spyOn(api, 'match').mockResolvedValue(match);
  vi.spyOn(api, 'decideMatch').mockResolvedValue({ merge_performed: false });
});
afterEach(() => vi.restoreAllMocks());
it('preserves alternative facts, precision, sources, and navigation without confirming anything', async () => {
  mount();
  expect((await screen.findAllByText('Иван Петров'))[0]).toBeInTheDocument();
  expect(screen.getByText('Приблизительно: 1850')).toBeInTheDocument();
  expect(screen.getByText('Точное значение: 1851')).toBeInTheDocument();
  expect(screen.getByText('Точное значение: Кузнец')).toBeInTheDocument();
  expect(screen.getByText('Противоречит фактам: f1')).toBeInTheDocument();
  expect(screen.getAllByRole('link', { name: 'Открыть документ-источник' })[0]).toHaveAttribute(
    'href',
    '/documents/doc?page_id=page',
  );
  expect(
    await screen.findByRole('link', { name: 'Сравнить и проверить совпадение' }),
  ).toHaveAttribute('href', '/matches/match1');
  const query = vi.mocked(api.relationships).mock.calls[0][0];
  expect(query.get('participant_id')).toBe('m1');
  expect(query.get('include_rejected')).toBe('true');
  expect(screen.getByRole('link', { name: 'Открыть дерево документа' })).toHaveAttribute(
    'href',
    '/tree?document_id=doc&participant_id=m1',
  );
  expect(api.decideMatch).not.toHaveBeenCalled();
});
it.each([
  ['confirm', 'Подтвердить совпадение', 'confirmed', 'Совпадение подтверждено исследователем'],
  ['reject', 'Отклонить совпадение', 'rejected', 'Совпадение отклонено'],
] as const)(
  'saves %s for the reviewed revision and refetches authoritative data',
  async (action, button, status, label) => {
    vi.mocked(api.match)
      .mockResolvedValueOnce(match)
      .mockResolvedValue({ ...match, status });
    mount('/matches/match1');
    await screen.findByText('Предполагаемое совпадение');
    await userEvent.type(screen.getByLabelText('Основание решения'), 'Проверен скан');
    await userEvent.click(screen.getByRole('button', { name: button }));
    expect(await screen.findByText(label)).toBeInTheDocument();
    expect(api.decideMatch).toHaveBeenCalledWith(
      'match1',
      { action, revision_id: 'rev1', reason: 'Проверен скан' },
      expect.any(AbortSignal),
    );
    expect(api.match).toHaveBeenCalledTimes(2);
    expect(
      screen.getByText('Решение сохранено. Объединение персон не выполнялось.'),
    ).toBeInTheDocument();
  },
);
it.each([409, 500])(
  'preserves the proposal and blocks another write after error %s',
  async (status) => {
    vi.mocked(api.decideMatch).mockRejectedValue(new ApiError(status));
    mount('/matches/match1');
    await screen.findByText('Предполагаемое совпадение');
    await userEvent.click(screen.getByRole('button', { name: 'Подтвердить совпадение' }));
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Отклонить совпадение' })).toBeDisabled(),
    );
    expect(screen.getByText('Предполагаемое совпадение')).toBeInTheDocument();
    expect(api.match).toHaveBeenCalledTimes(status === 409 ? 2 : 1);
  },
);
it('distinguishes a saved decision from a failed refresh', async () => {
  vi.mocked(api.match).mockResolvedValueOnce(match).mockRejectedValue(new ApiError(503));
  mount('/matches/match1');
  await screen.findByText('Предполагаемое совпадение');
  await userEvent.click(screen.getByRole('button', { name: 'Отклонить совпадение' }));
  expect(
    await screen.findByText(
      'Решение сохранено, но повторное получение данных не удалось. Обновите данные.',
    ),
  ).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Подтвердить совпадение' })).toBeDisabled();
});
it('prevents duplicate writes while a decision is pending', async () => {
  vi.mocked(api.decideMatch).mockReturnValue(new Promise(() => {}));
  mount('/matches/match1');
  await screen.findByText('Предполагаемое совпадение');
  await userEvent.dblClick(screen.getByRole('button', { name: 'Подтвердить совпадение' }));
  expect(api.decideMatch).toHaveBeenCalledTimes(1);
});
it('disables decisions for stale data', async () => {
  vi.mocked(api.match).mockResolvedValue({ ...match, current: false });
  mount('/matches/match1');
  expect(await screen.findByRole('button', { name: 'Подтвердить совпадение' })).toBeDisabled();
});
it('shows read-only comparison for viewers', async () => {
  user = viewer;
  mount('/matches/match1');
  await screen.findByText('Предполагаемое совпадение');
  expect(screen.queryByRole('button', { name: 'Подтвердить совпадение' })).not.toBeInTheDocument();
});
it('keeps biography visible when secondary lists fail', async () => {
  vi.mocked(api.matches).mockRejectedValue(new ApiError(503));
  mount();
  expect((await screen.findAllByText('Иван Петров'))[0]).toBeInTheDocument();
  expect(await screen.findByText('Сервис временно недоступен.')).toBeInTheDocument();
  expect(screen.getByText('Точное значение: Кузнец')).toBeInTheDocument();
});

it('replaces a conflicted proposal with authoritative state without claiming success', async () => {
  vi.mocked(api.match)
    .mockResolvedValueOnce(match)
    .mockResolvedValue({ ...match, revision_id: 'concurrent-revision', status: 'rejected' });
  vi.mocked(api.decideMatch).mockRejectedValue(new ApiError(409));
  mount('/matches/match1');
  await screen.findByText('Предполагаемое совпадение');
  await userEvent.click(screen.getByRole('button', { name: 'Подтвердить совпадение' }));
  expect(await screen.findByText('Совпадение отклонено')).toBeInTheDocument();
  expect(screen.getByText(/Ревизия: concurrent-revision/)).toBeInTheDocument();
  expect(
    screen.queryByText('Решение сохранено. Объединение персон не выполнялось.'),
  ).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Подтвердить совпадение' })).toBeDisabled();
});
