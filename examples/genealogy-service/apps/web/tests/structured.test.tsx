import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, RouterProvider, Link } from 'react-router-dom';
import { beforeEach, afterEach, expect, it, vi } from 'vitest';
import { useState } from 'react';
import { StructuredReviewPanel } from '../src/components/StructuredReviewPanel';
import { DraftGuardProvider, useDraftGuard } from '../src/navigation/DraftGuard';
import { api, ApiError } from '../src/api/client';
import type { StructuredPage, StructuredCorrection, User } from '../src/api/types';
import { researcher, viewer } from './fixtures';

let user: User = researcher;
vi.mock('../src/auth/AuthProvider', () => ({ useAuth: () => ({ user }) }));
const ref = {
  source_id: 'source-1',
  document_id: 'doc-1',
  page_id: 'page-1',
  quote: 'Петров Иван Петрович родился около 1860 года',
};
const value = {
  value: '1860',
  precision: 'approximate' as const,
  earliest: null,
  latest: null,
  original: 'около 1860 года',
};
const name = {
  ...value,
  value: 'Петров Иван Петрович',
  precision: 'exact' as const,
  original: 'Петров Иван Петрович',
};
const mention = {
  id: 'mention-1',
  name,
  person_id: null,
  source_refs: [ref],
  original_text: ref.quote,
  confidence: 0.5,
};
const fact = {
  id: 'fact-1',
  subject_id: 'mention-1',
  subject_kind: 'mention',
  predicate: 'birth_date',
  value,
  source_refs: [ref],
  confidence: 0.5,
  basis: 'fixture',
  status: 'proposed',
  revision: 1,
  contradicts_ids: [],
  depends_on_ids: [],
};
const page: StructuredPage = {
  page_id: 'page-1',
  status: 'available',
  artifact_version_id: 'extract-1',
  input_version_id: 'ocr-1',
  mentions: [mention],
  facts: [fact],
  review: {
    revision: 'a'.repeat(64),
    base_sha256: 'b'.repeat(64),
    effective_mentions: [mention],
    effective_facts: [fact],
    field_corrections: {},
    applied_correction_ids: [],
    previous_correction_count: 0,
    needs_recalculation: false,
  },
};
const saved: StructuredCorrection = {
  id: 'review-1',
  document_id: 'doc-1',
  page_id: 'page-1',
  artifact_version_id: 'extract-1',
  author_id: 'researcher',
  created_at: '2026-11-09T06:00:00Z',
  operation: 'fact_value',
  target_id: 'fact-1',
  predicate: 'birth_date',
  value,
  previous_value: value,
  source_refs: [ref],
  reason: null,
  active: true,
};
beforeEach(() => {
  user = researcher;
  vi.spyOn(api, 'structuredHistory').mockResolvedValue({
    items: [],
    total: 0,
    limit: 100,
    offset: 0,
  });
});
afterEach(() => {
  vi.restoreAllMocks();
});
function Probe() {
  const guard = useDraftGuard();
  return <button onClick={() => guard.setDirty(false)}>Сбросить только OCR</button>;
}
function show(initial = page) {
  let update!: (value: StructuredPage) => void;
  const refresh = vi.fn();
  function Content() {
    const [data, setData] = useState(initial);
    update = setData;
    return (
      <DraftGuardProvider>
        <Link to="/elsewhere">В каталог</Link>
        <Probe />
        <StructuredReviewPanel
          documentId="doc-1"
          pageId="page-1"
          pageNumber={1}
          data={data}
          loading={false}
          onRefresh={refresh}
          onSource={vi.fn()}
          revision={0}
        />
      </DraftGuardProvider>
    );
  }
  const router = createMemoryRouter([{ path: '*', element: <Content /> }]);
  render(<RouterProvider router={router} />);
  return { refresh, router, update: (value: StructuredPage) => act(() => update(value)) };
}
it('renders source-linked people, approximate values, historical wording and genuinely empty unknown fields', async () => {
  show();
  expect(screen.getByRole('heading', { name: 'ФИО: Петров Иван Петрович' })).toBeVisible();
  expect(screen.getByText('1860', { selector: '.fact-value' })).toBeVisible();
  expect(screen.getByText('Историческая формулировка: около 1860 года')).toBeVisible();
  expect(screen.getByLabelText('Пол: значение отсутствует')).toBeEmptyDOMElement();
  await userEvent.click(screen.getAllByText('Источник · страница 1')[0]);
  expect(screen.getAllByText(ref.quote, { selector: 'blockquote' })[0]).toBeVisible();
});
it('viewer reads automatic/manual alternatives and cannot open an editing form', async () => {
  user = viewer;
  show({
    ...page,
    review: {
      ...page.review!,
      effective_mentions: [{ ...mention, name: { ...name, value: 'Петровъ Иванъ Петровичъ' } }],
      field_corrections: { 'mention:mention-1': 'review-1' },
      applied_correction_ids: ['review-1'],
      needs_recalculation: true,
    },
  });
  expect(screen.getByText('Автоматическое ФИО: Петров Иван Петрович')).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Исправить ФИО' })).not.toBeInTheDocument();
  expect(screen.getByText(/Зависимые предположения требуют пересмотра/)).toBeVisible();
});
it('saves only one fact with exact base/revision and leaves the original/source immutable', async () => {
  const original = JSON.stringify(page);
  const save = vi.spyOn(api, 'correctStructured').mockResolvedValue(saved);
  const { refresh } = show();
  await userEvent.click(screen.getByRole('button', { name: 'Исправить Дата рождения' }));
  await userEvent.clear(screen.getByLabelText('Исправленное значение'));
  await userEvent.type(screen.getByLabelText('Исправленное значение'), '1861');
  await userEvent.click(screen.getByRole('button', { name: 'Сохранить исправление сведений' }));
  await waitFor(() =>
    expect(save).toHaveBeenCalledWith(
      'doc-1',
      expect.objectContaining({
        operation: 'fact_value',
        target_id: 'fact-1',
        artifact_version_id: 'extract-1',
        based_on_sha256: 'b'.repeat(64),
        expected_revision: 'a'.repeat(64),
        value: { ...value, value: '1861' },
      }),
      expect.any(AbortSignal),
    ),
  );
  expect(save.mock.calls[0][1]).not.toHaveProperty('author_id');
  expect(save.mock.calls[0][1]).not.toHaveProperty('source_refs');
  expect(await screen.findByText(/Исправление сведений сохранено/)).toBeVisible();
  expect(refresh).toHaveBeenCalled();
  expect(JSON.stringify(page)).toBe(original);
});
it('keeps a conflicting draft when current server data is reloaded and does not silently rebase', async () => {
  const save = vi.spyOn(api, 'correctStructured').mockRejectedValue(new ApiError(409));
  const { update, refresh } = show();
  await userEvent.click(screen.getByRole('button', { name: 'Исправить ФИО' }));
  fireEvent.change(screen.getByLabelText('Исправленное значение'), {
    target: { value: 'Моя правка ѣ' },
  });
  await userEvent.click(screen.getByRole('button', { name: 'Сохранить исправление сведений' }));
  expect(await screen.findByText(/Конфликт версии. Введённые сведения остались/)).toBeVisible();
  await userEvent.click(
    screen.getByRole('button', { name: 'Обновить актуальные сведения, сохранив черновик' }),
  );
  expect(refresh).toHaveBeenCalled();
  update({ ...page, review: { ...page.review!, revision: 'c'.repeat(64) } });
  expect(screen.getByLabelText('Исправленное значение')).toHaveValue('Моя правка ѣ');
  await userEvent.click(screen.getByRole('button', { name: 'Сохранить исправление сведений' }));
  expect(save.mock.calls[1][1].expected_revision).toBe('a'.repeat(64));
});
it('warns on navigation and tracks structured changes independently from the OCR editor', async () => {
  const { router } = show();
  await userEvent.click(screen.getByRole('button', { name: 'Исправить ФИО' }));
  fireEvent.change(screen.getByLabelText('Исправленное значение'), {
    target: { value: 'Не сохранено' },
  });
  await userEvent.click(screen.getByRole('button', { name: 'Сбросить только OCR' }));
  await userEvent.click(screen.getByRole('link', { name: 'В каталог' }));
  expect(screen.getByRole('dialog')).toBeVisible();
  expect(router.state.location.pathname).toBe('/');
  await userEvent.click(screen.getByRole('button', { name: 'Остаться' }));
  expect(screen.getByLabelText('Исправленное значение')).toHaveValue('Не сохранено');
});
it('can add a missing fact with a range and retains older extraction history', async () => {
  const save = vi.spyOn(api, 'correctStructured').mockResolvedValue(saved);
  vi.mocked(api.structuredHistory).mockResolvedValue({
    items: [{ ...saved, active: false }],
    total: 1,
    limit: 100,
    offset: 0,
  });
  show({
    ...page,
    review: { ...page.review!, previous_correction_count: 1, needs_recalculation: true },
  });
  await userEvent.click(
    screen.getByRole('button', { name: 'Добавить факт или альтернативное значение' }),
  );
  await userEvent.selectOptions(screen.getByLabelText('Вид факта'), 'death_date');
  await userEvent.selectOptions(screen.getByLabelText('Точность'), 'range');
  await userEvent.type(screen.getByLabelText('Ранняя граница'), '1900');
  await userEvent.type(screen.getByLabelText('Поздняя граница'), '1905');
  await userEvent.click(screen.getByRole('button', { name: 'Сохранить исправление сведений' }));
  await waitFor(() =>
    expect(save).toHaveBeenCalledWith(
      'doc-1',
      expect.objectContaining({
        operation: 'add_fact',
        target_id: 'mention-1',
        predicate: 'death_date',
        value: expect.objectContaining({ precision: 'range', earliest: '1900', latest: '1905' }),
      }),
      expect.any(AbortSignal),
    ),
  );
  await userEvent.click(screen.getByText('История ручных исправлений · 1'));
  expect(await screen.findByText('Прежнее извлечение')).toBeVisible();
});
