import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { beforeEach, afterEach, expect, it, vi } from 'vitest';
import { api, ApiError } from '../src/api/client';
import type { Relation, MentionCard, User } from '../src/api/types';
import { AppRoutes } from '../src/App';
import { DraftGuardProvider } from '../src/navigation/DraftGuard';
import { researcher, viewer } from './fixtures';
import { multipage, ocr1 } from './ocr-fixtures';

// Relationship route tests do not exercise the independently developed tree renderer.
vi.mock('../src/pages/Tree', () => ({ TreePage: () => null }));

let user: User | null = researcher;
vi.mock('../src/auth/AuthProvider', () => ({
  useAuth: () => ({ user, notice: '', login: vi.fn(), logout: vi.fn() }),
}));
const spec: Relation['relationship'] = {
  kind: 'parent',
  parentage: 'unknown',
  adoption_basis: 'unspecified',
  marital_status: 'unspecified',
};
const row: Relation = {
  id: 'r1',
  endpoint_kind: 'mention',
  source_endpoint: 'm1',
  target_endpoint: 'm2',
  type: 'parent',
  direction: 'parent_to_child',
  origin: 'automatic',
  author_id: null,
  status: 'proposed',
  decision_version: 0,
  revision_id: 'rev-1',
  revision: 1,
  reviewed_revision_id: null,
  relationship: spec,
  reviewed_relationship: null,
  reviewed_evidence_current: null,
  reviewed_source_refs: [],
  adoption_basis: 'unspecified',
  confidence_percent: 65,
  current: true,
  evidence_current: true,
  freshness: 'current',
  source_refs: [
    {
      document_id: 'doc-1',
      page_id: 'page-1',
      source_id: 'archive',
      quote: 'Иван — сын Петра',
      input_version_id: 'ocr-1',
      extraction_version_id: 'extract-1',
      image_url: 'https://untrusted.example/image',
    },
  ],
  evidence: [],
  result: { subject: { label: 'Пётр' }, object: { label: 'Иван' }, relationship: spec },
  input_versions: {},
  input_fingerprint: 'a'.repeat(64),
  context_sha256: 'b'.repeat(64),
  config_version: 'c026',
  marriage_event: null,
  parentage: 'unknown',
  history_url: '/api/v1/relationships/r1/history',
};
const card = (id: string): MentionCard => ({
  mention_id: id,
  document_id: 'doc-1',
  page_id: 'page-1',
  current: true,
  text_version_id: 'ocr-1',
  extraction_version_id: 'extract-1',
  record: {
    record: {
      mention: {
        name: { value: id === 'm1' ? 'Пётр' : 'Иван', precision: 'exact' },
        original_text: 'Синтетический источник',
        source_refs: [],
      },
      facts: [],
    },
  },
});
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
  const view = render(<RouterProvider router={router} />);
  return { router, ...view };
}
beforeEach(() => {
  user = researcher;
  vi.spyOn(api, 'relationships').mockImplementation(async (params) => ({
    items:
      params.get('include_low_confidence') === 'true'
        ? [row, { ...row, id: 'weak', confidence_percent: 12 }]
        : [row],
    total: params.get('include_low_confidence') === 'true' ? 2 : 1,
    offset: 0,
    limit: 20,
    publication_threshold: 35,
  }));
  vi.spyOn(api, 'relationship').mockResolvedValue(row);
  vi.spyOn(api, 'mentions').mockResolvedValue({
    items: [card('m1'), card('m2')],
    total: 2,
    limit: 20,
    offset: 0,
  });
  vi.spyOn(api, 'decideRelation').mockResolvedValue({});
  vi.spyOn(api, 'manualRelation').mockResolvedValue({
    ...row,
    origin: 'manual',
    confidence_percent: null,
    status: 'confirmed',
    result: { warnings: ['Противоречивое направление: сохранено для проверки'] },
  });
  vi.spyOn(api, 'indexMentions').mockResolvedValue({ complete: true, next_after_page_id: null });
  vi.spyOn(api, 'relationHistory').mockResolvedValue({
    revisions: [
      { id: 'rev-1', revision: 1, current: false, result: { original: 'Старое доказательство' } },
    ],
    decisions: [
      {
        id: 'd1',
        action: 'confirm',
        reviewer_id: 'researcher',
        decision_version: 1,
        revision_id: 'rev-1',
        created_at: '2026-11-10',
        reason: 'Проверен источник',
      },
    ],
    revision_total: 1,
    decision_total: 1,
    limit: 20,
    offset: 0,
  });
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});
it('hides weak proposals, toggles server filtering and restores it from the URL on reopening', async () => {
  const first = mount();
  await screen.findByText('Автоматическое предложение · Оценка алгоритма: 65%');
  expect(
    screen.queryByText('Автоматическое предложение · Оценка алгоритма: 12%'),
  ).not.toBeInTheDocument();
  await userEvent.click(screen.getByLabelText('Показать предположения'));
  await screen.findByText('Автоматическое предложение · Оценка алгоритма: 12%');
  const url = first.router.state.location.pathname + first.router.state.location.search;
  expect(url).toContain('include_low_confidence=true');
  first.unmount();
  mount(url);
  expect(screen.getByLabelText('Показать предположения')).toBeChecked();
  await screen.findByText('Автоматическое предложение · Оценка алгоритма: 12%');
  await userEvent.click(screen.getByLabelText('Показать предположения'));
  await waitFor(() =>
    expect(
      screen.queryByText('Автоматическое предложение · Оценка алгоритма: 12%'),
    ).not.toBeInTheDocument(),
  );
});
it('sends person/type/status/search/sort filters to the existing API and resets pagination', async () => {
  mount('/relationships?offset=20');
  await screen.findByText('Автоматическое предложение · Оценка алгоритма: 65%');
  fireEvent.change(screen.getByLabelText('ID участника (упоминание)'), { target: { value: 'm1' } });
  fireEvent.change(screen.getByLabelText('Тип отношения'), { target: { value: 'parent' } });
  fireEvent.change(screen.getByLabelText('Статус'), { target: { value: 'rejected' } });
  fireEvent.change(screen.getByLabelText('Сортировка'), { target: { value: 'confidence_desc' } });
  fireEvent.change(screen.getByLabelText('Поиск по имени, цитате или ID'), {
    target: { value: 'Пётр' },
  });
  await waitFor(() => {
    const params = vi.mocked(api.relationships).mock.calls.at(-1)![0];
    expect(Object.fromEntries(params)).toMatchObject({
      participant_id: 'm1',
      type: 'parent',
      status: 'rejected',
      sort: 'confidence_desc',
      q: 'Пётр',
      include_rejected: 'true',
      offset: '0',
    });
  });
});
it('separates confirmed status, stale evidence, reviewed revision and a new automatic result', async () => {
  vi.mocked(api.relationship).mockResolvedValue({
    ...row,
    status: 'confirmed',
    freshness: 'stale',
    current: false,
    confidence_percent: 10,
    reviewed_revision_id: 'older',
    reviewed_evidence_current: false,
  });
  mount('/relationships/r1');
  await screen.findByText('Подтверждено исследователем');
  expect(screen.getByText('Исходные данные устарели')).toBeVisible();
  expect(screen.getByText('Доказательства проверенной ревизии устарели')).toBeVisible();
  expect(screen.getByText(/Новый результат алгоритма ещё не проверен/)).toBeVisible();
  expect(screen.getByRole('button', { name: 'Подтвердить связь' })).toBeDisabled();
  expect(screen.getByText('Автоматическое предложение · Оценка алгоритма: 10%')).toBeVisible();
});
it('does not invent 100 percent for a manual relation and labels rejected edges', async () => {
  vi.mocked(api.relationship).mockResolvedValue({
    ...row,
    status: 'rejected',
    origin: 'manual',
    confidence_percent: null,
  });
  mount('/relationships/r1');
  await screen.findByText('Отклонено — не действующее родство');
  expect(screen.getByText('Ручное отношение · Оценка алгоритма отсутствует')).toBeVisible();
  expect(screen.queryByText(/100%/)).not.toBeInTheDocument();
});
it('makes explicit versioned decisions and reads authoritative state after success', async () => {
  vi.mocked(api.relationship)
    .mockResolvedValueOnce(row)
    .mockResolvedValue({
      ...row,
      status: 'confirmed',
      decision_version: 1,
      reviewed_revision_id: row.revision_id,
    });
  mount('/relationships/r1');
  await screen.findByRole('button', { name: 'Подтвердить связь' });
  expect(api.decideRelation).not.toHaveBeenCalled();
  await userEvent.type(screen.getByLabelText('Основание решения'), 'Проверен скан');
  await userEvent.click(screen.getByRole('button', { name: 'Подтвердить связь' }));
  await screen.findByText('Решение сохранено.');
  expect(api.decideRelation).toHaveBeenCalledWith(
    'r1',
    expect.objectContaining({
      revision_id: 'rev-1',
      expected_decision_version: 0,
      action: 'confirm',
      request_id: expect.any(String),
      reason: 'Проверен скан',
    }),
    expect.any(AbortSignal),
  );
  expect(screen.getByText('Подтверждено исследователем')).toBeVisible();
});
it('keeps a request ID for a transport retry and does not double-submit while pending', async () => {
  vi.mocked(api.decideRelation).mockRejectedValueOnce(new ApiError(0)).mockResolvedValue({});
  mount('/relationships/r1');
  await screen.findByRole('button', { name: 'Отклонить связь' });
  await userEvent.click(screen.getByRole('button', { name: 'Отклонить связь' }));
  await screen.findByRole('alert');
  await userEvent.click(screen.getByRole('button', { name: 'Отклонить связь' }));
  await screen.findByText('Решение сохранено.');
  expect(vi.mocked(api.decideRelation).mock.calls[0][1].request_id).toBe(
    vi.mocked(api.decideRelation).mock.calls[1][1].request_id,
  );
});
it('on 409 retains the reason, blocks decisions and offers an explicit refresh', async () => {
  vi.mocked(api.decideRelation).mockRejectedValue(new ApiError(409));
  mount('/relationships/r1');
  await screen.findByRole('button', { name: 'Подтвердить связь' });
  await userEvent.type(screen.getByLabelText('Основание решения'), 'Мой комментарий');
  await userEvent.click(screen.getByRole('button', { name: 'Подтвердить связь' }));
  await screen.findByText(/Связь или доказательства изменились/);
  expect(screen.queryByText('Решение сохранено.')).not.toBeInTheDocument();
  expect(screen.getByLabelText('Основание решения')).toHaveValue('Мой комментарий');
  expect(screen.getByRole('button', { name: 'Подтвердить связь' })).toBeDisabled();
  await userEvent.click(screen.getByRole('button', { name: 'Обновить данные' }));
  await waitFor(() =>
    expect(screen.getByRole('button', { name: 'Подтвердить связь' })).toBeEnabled(),
  );
});
it.each([401, 403])('shows HTTP %s without claiming a decision succeeded', async (status) => {
  vi.mocked(api.decideRelation).mockRejectedValue(new ApiError(status));
  mount('/relationships/r1');
  await screen.findByRole('button', { name: 'Подтвердить связь' });
  await userEvent.click(screen.getByRole('button', { name: 'Подтвердить связь' }));
  await screen.findByRole('alert');
  expect(screen.queryByText('Решение сохранено.')).not.toBeInTheDocument();
});
it('viewer reads history and cannot see mutation controls', async () => {
  user = viewer;
  mount('/relationships/r1');
  await screen.findByText('Предположение — требует проверки');
  expect(screen.queryByRole('button', { name: 'Подтвердить связь' })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole('button', { name: 'История решений и ревизий' }));
  await screen.findByText(/Решение №1/);
  expect(screen.getByText(/Проверен источник/)).toBeVisible();
  expect(api.decideRelation).not.toHaveBeenCalled();
});
it('anonymous direct links are redirected before protected requests', async () => {
  user = null;
  mount('/relationships/r1');
  await screen.findByRole('heading', { name: /С возвращением|Вход|Войти/i });
  expect(api.relationship).not.toHaveBeenCalled();
  expect(api.relationships).not.toHaveBeenCalled();
});
it('adds a manual relation without an automatic suggestion and keeps null confidence', async () => {
  mount();
  await userEvent.click(screen.getByText('Добавить отношение вручную'));
  await userEvent.selectOptions(await screen.findByLabelText('Первый участник'), 'm1');
  await userEvent.selectOptions(screen.getByLabelText('Второй участник'), 'm2');
  await userEvent.type(
    screen.getByLabelText('Утверждение / известный источник'),
    'Архивное исследование',
  );
  await userEvent.click(screen.getByRole('button', { name: 'Сохранить ручное отношение' }));
  await screen.findByText('Ручное отношение сохранено. Открыть');
  expect(api.manualRelation).toHaveBeenCalledWith(
    expect.objectContaining({
      subject_mention_id: 'm1',
      object_mention_id: 'm2',
      assertion: 'Архивное исследование',
      request_id: expect.any(String),
    }),
    expect.any(AbortSignal),
  );
  expect(screen.getByText('Противоречивое направление: сохранено для проверки')).toBeVisible();
});
it('opens the exact source through authenticated methods and revokes the scan Blob', async () => {
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      disconnect() {}
    },
  );
  URL.createObjectURL = vi.fn().mockReturnValue('blob:protected-scan');
  URL.revokeObjectURL = vi.fn();
  vi.spyOn(api, 'document').mockResolvedValue(multipage);
  vi.spyOn(api, 'result').mockResolvedValue(ocr1);
  vi.spyOn(api, 'image').mockResolvedValue(new Blob(['png'], { type: 'image/png' }));
  const view = mount('/relationships/r1');
  await userEvent.click(await screen.findByRole('button', { name: 'Открыть скан и точный OCR' }));
  const image = await screen.findByRole('img', { hidden: true });
  expect(image).toHaveAttribute('src', 'blob:protected-scan');
  expect(api.image).toHaveBeenCalledWith('doc-1', 'page-1', expect.any(AbortSignal));
  expect(api.result).toHaveBeenCalledWith('doc-1', 'ocr-1', expect.any(AbortSignal));
  expect(screen.getByText(/Въ селѣ Ивановскомъ/)).toBeVisible();
  view.unmount();
  expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:protected-scan');
});

it('reports a saved relationship decision separately when its authoritative refresh fails', async () => {
  vi.mocked(api.relationship).mockResolvedValueOnce(row).mockRejectedValueOnce(new ApiError(503));
  mount('/relationships/r1');
  await userEvent.click(await screen.findByRole('button', { name: 'Подтвердить связь' }));
  expect(
    await screen.findByText(
      'Решение сохранено, но повторное получение связи не удалось. Обновите данные.',
    ),
  ).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Подтвердить связь' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Отклонить связь' })).toBeDisabled();
  expect(screen.getByText('Предположение — требует проверки')).toBeInTheDocument();
});
