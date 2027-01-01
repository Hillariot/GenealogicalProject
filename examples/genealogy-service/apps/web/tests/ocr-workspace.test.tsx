import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, Link, RouterProvider } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { api, ApiError } from '../src/api/client';
import { DraftGuardProvider } from '../src/navigation/DraftGuard';
import { OcrWorkspace } from '../src/components/OcrWorkspace';
import { researcher, viewer, job } from './fixtures';
import { correction, multipage, ocr1, ocr2, structured } from './ocr-fixtures';
import type { Artifact, StructuredPage, StructuredResult, User } from '../src/api/types';

vi.mock('../src/components/StructuredReviewPanel', () => ({
  StructuredReviewPanel: ({ data, loading }: { data?: StructuredPage; loading: boolean }) => (
    <button disabled={loading || !data} data-testid="structured-edit">
      {data?.artifact_version_id || 'no structured result'}
    </button>
  ),
}));
let user: User = researcher;
vi.mock('../src/auth/AuthProvider', () => ({ useAuth: () => ({ user }) }));
vi.mock('../src/components/ScanViewer', () => ({
  ScanViewer: ({ page }: { page: { page_number: number } }) => (
    <div>Оригинал страницы {page.page_number}</div>
  ),
}));
beforeEach(() => {
  user = researcher;
  vi.spyOn(api, 'allResults').mockResolvedValue([ocr1, ocr2]);
  vi.spyOn(api, 'structured').mockResolvedValue(structured);
  vi.spyOn(api, 'jobs').mockResolvedValue([]);
  vi.spyOn(api, 'document').mockResolvedValue(multipage);
});
afterEach(() => {
  vi.restoreAllMocks();
});
function show() {
  const router = createMemoryRouter([
    {
      path: '*',
      element: (
        <DraftGuardProvider>
          <Link to="/elsewhere">В каталог</Link>
          <OcrWorkspace document={multipage} />
        </DraftGuardProvider>
      ),
    },
  ]);
  render(<RouterProvider router={router} />);
  return router;
}
async function ready() {
  return await screen.findByRole('textbox', { name: 'Текст страницы' });
}
async function edit() {
  const textarea = await ready();
  await userEvent.click(screen.getByRole('button', { name: 'Вписать текст' }));
  expect(textarea).not.toHaveAttribute('readonly');
  return textarea;
}
it('starts one integration job for a newly uploaded document without text', async () => {
  vi.mocked(api.allResults).mockResolvedValue([]);
  const queued = { ...job, kind: 'integration' as const };
  const process = vi.spyOn(api, 'processDocument').mockResolvedValue(queued);
  show();
  const start = await screen.findByRole('button', { name: 'Обработать документ' });
  await waitFor(() => expect(start).toBeEnabled());
  await userEvent.click(start);
  expect(await screen.findByText('Обработка документа поставлена в очередь.')).toBeVisible();
  expect(start).toBeDisabled();
  expect(process).toHaveBeenCalledExactlyOnceWith(multipage.id, expect.any(AbortSignal));
});
const failedJob = {
  ...job,
  status: 'failed' as const,
  stage: 'extraction',
  error: 'Some pages could not be extracted',
  processing_enabled: true,
};
it('retries a failed job, keeps its error until submission and refreshes the document', async () => {
  const queued = {
    ...failedJob,
    status: 'queued' as const,
    attempt_count: 2,
    error: null,
    dispatch_error: 'Queue is temporarily unavailable',
    attempts: [
      {
        id: 'attempt-1',
        attempt_number: 1,
        status: 'failed' as const,
        stage: 'extraction',
        error: failedJob.error,
        failure_code: 'EXTRACTION_PARTIAL',
        created_at: job.created_at,
        started_at: null,
        finished_at: null,
      },
    ],
  };
  vi.mocked(api.jobs).mockResolvedValue([failedJob]);
  const retry = vi.spyOn(api, 'retryJob').mockImplementation(async () => {
    vi.mocked(api.jobs).mockResolvedValue([queued]);
    return queued;
  });
  show();
  expect(await screen.findByText(/Не удалось завершить обработку/)).toBeVisible();
  const button = screen.getByRole('button', { name: 'Повторить обработку' });
  await waitFor(() => expect(button).toBeEnabled());
  await userEvent.click(button);
  expect(await screen.findByText('Новая попытка задания поставлена в очередь.')).toBeVisible();
  expect(await screen.findByText('Попытки: 2 / 3')).toBeVisible();
  expect(screen.getByText(/Очередь обработки временно недоступна/)).toBeVisible();
  expect(screen.getByText(/Предыдущая попытка не завершена/)).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Повторить обработку' })).not.toBeInTheDocument();
  expect(retry).toHaveBeenCalledExactlyOnceWith(failedJob.id, expect.any(AbortSignal));
});
it('shows errors to a viewer but offers no retry action', async () => {
  user = viewer;
  vi.mocked(api.jobs).mockResolvedValue([failedJob]);
  show();
  expect(await screen.findByText(/Не удалось завершить обработку/)).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Повторить обработку' })).not.toBeInTheDocument();
});
it.each([null, 'calls'] as const)(
  'offers extraction retry and partial tree even after relationships were published (%s)',
  async (exhausted) => {
    vi.mocked(api.jobs).mockResolvedValue([
      {
        ...failedJob,
        relationship_progress: { phase: 'completed', scope: 'pages', relationships: 54 },
        semantic_progress: {
          cpu_layout_seconds: 0,
          v4_submitted_chars: 0,
          verified_chars: 0,
          submitted_chars: 0,
          analyzed_chars: 0,
          unfinished_windows: 0,
          unconfirmed_claims: 0,
          needs_review: 0,
          restored_tasks: 0,
          v4_rejected: 0,
          review_items: [],
          phase: 'partial',
          retry_pending: 1,
          completed: 3,
          total: 4,
          covered: 3902,
          chars: 5183,
          candidates: 42,
          checked_people: 42,
          checked_claims: 86,
          mass_absent: 0,
          mentions: 42,
          facts: 86,
          links: 54,
          available: 1,
          seconds: 208,
          active_seconds: 208,
          active_seconds_partial: false,
          cycles: 1,
          restored: 4,
          restored_completed: 3,
          calls: 6,
          tokens: 10000,
          stalls: 0,
          exhausted_reason: exhausted,
        },
        attempts: [
          {
            id: 'attempt-1',
            attempt_number: 1,
            status: 'failed',
            stage: 'extraction',
            error: failedJob.error,
            failure_code: 'EXTRACTION_PARTIAL',
            created_at: job.created_at,
            started_at: null,
            finished_at: null,
          },
        ],
      },
    ]);
    show();
    expect(await screen.findByRole('link', { name: 'Открыть доступное дерево' })).toHaveAttribute(
      'href',
      '/tree?document_id=' + multipage.id + '&mode=overview',
    );
    await ready();
    const retry = screen.getByRole('button', { name: 'Продолжить извлечение сведений' });
    if (exhausted) expect(retry).toBeDisabled();
    else await waitFor(() => expect(retry).toBeEnabled());
    expect(screen.queryByRole('button', { name: 'Повторить этап связей' })).not.toBeInTheDocument();
  },
);
it('shows when a failed job has exhausted its attempts', async () => {
  vi.mocked(api.jobs).mockResolvedValue([{ ...failedJob, attempt_count: failedJob.max_attempts }]);
  show();
  expect(await screen.findByText(/Лимит попыток исчерпан/)).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Повторить обработку' })).not.toBeInTheDocument();
});
it('pairs the correct scan/text on multiple pages, retains Unicode and shows partial OCR', async () => {
  show();
  expect(await ready()).toHaveValue((ocr1.payload.data as { text: string }).text);
  expect(screen.getByText('Оригинал страницы 1')).toBeVisible();
  await userEvent.click(screen.getByRole('button', { name: 'Следующая →' }));
  expect(await ready()).toHaveValue('Страница вторая');
  expect(screen.getByText('Оригинал страницы 2')).toBeVisible();
  expect(screen.getByText(/Распознавание завершено частично/)).toBeVisible();
});
it('defaults to a correction when a newer machine version is present', async () => {
  vi.mocked(api.allResults).mockResolvedValue([ocr1, correction, ocr2]);
  show();
  expect(await ready()).toHaveValue((correction.payload.data as { text: string }).text);
  expect(screen.getByRole('combobox', { name: 'История версий' })).toHaveValue(correction.id);
  for (const artifact of [correction, ocr1, ocr2]) {
    expect(document.body).not.toHaveTextContent(artifact.id);
    expect(document.body).not.toHaveTextContent(artifact.sha256);
  }
  await userEvent.selectOptions(screen.getByRole('combobox', { name: 'История версий' }), ocr1.id);
  expect(await ready()).toHaveValue((ocr1.payload.data as { text: string }).text);
});
it('viewer can read history but cannot edit, save or reprocess', async () => {
  user = viewer;
  vi.mocked(api.allResults).mockResolvedValue([correction, ocr1, ocr2]);
  show();
  expect(await ready()).toHaveAttribute('readonly');
  expect(screen.queryByRole('button', { name: 'Вписать текст' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Обработать документ' })).not.toBeInTheDocument();
  await userEvent.selectOptions(screen.getByRole('combobox', { name: 'История версий' }), ocr1.id);
  expect(await ready()).toHaveValue((ocr1.payload.data as { text: string }).text);
  expect(screen.queryByRole('button', { name: 'Сохранить новую версию' })).not.toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: 'Повторно извлечь сведения' }),
  ).not.toBeInTheDocument();
});
it('saves exact text and checksum to an append-only version and marks extraction stale', async () => {
  const original = JSON.stringify(ocr1);
  const savedText = '  Въ селѣ\nі ѳ ѣ ѵ — исправлено.  ';
  const saved: Artifact = {
    ...correction,
    payload: { stage: 'correction', data: { text: savedText } },
  };
  vi.spyOn(api, 'correct').mockResolvedValue(saved);
  vi.mocked(api.allResults)
    .mockResolvedValueOnce([ocr1, ocr2])
    .mockResolvedValue([saved, ocr1, ocr2]);
  vi.mocked(api.structured)
    .mockResolvedValueOnce(structured)
    .mockResolvedValue({
      ...structured,
      pages: structured.pages.map((page) =>
        page.page_id === 'page-1' ? { ...page, status: 'stale' } : page,
      ),
    });
  show();
  const textarea = await edit();
  fireEvent.change(textarea, { target: { value: savedText } });
  expect(screen.getByRole('button', { name: 'Повторно извлечь сведения' })).toBeDisabled();
  await userEvent.click(screen.getByRole('button', { name: 'Сохранить новую версию' }));
  await waitFor(() =>
    expect(api.correct).toHaveBeenCalledWith(
      'doc-1',
      'ocr-1',
      {
        correction_id: expect.stringMatching(/^[a-zA-Z0-9_-]+$/),
        based_on_sha256: ocr1.sha256,
        text: savedText,
      },
      expect.any(AbortSignal),
    ),
  );
  expect(await screen.findByText(/Исправление сохранено новой версией/)).toBeVisible();
  expect(await screen.findByText('Извлечение устарело после изменения текста.')).toBeVisible();
  expect(screen.getByRole('combobox', { name: 'История версий' })).toHaveValue(saved.id);
  expect(await ready()).toHaveValue(savedText);
  expect(await ready()).toHaveAttribute('readonly');
  expect(JSON.stringify(ocr1)).toBe(original);
});
it('preserves a conflicting draft through history refresh and requires explicit discard before selecting another version', async () => {
  vi.spyOn(api, 'correct').mockRejectedValue(new ApiError(409));
  show();
  fireEvent.change(await edit(), { target: { value: 'Мой несохранённый текстъ' } });
  await userEvent.click(screen.getByRole('button', { name: 'Сохранить новую версию' }));
  expect(await screen.findByText(/Конфликт версии. Ваш текст сохранён/)).toBeVisible();
  vi.mocked(api.allResults).mockResolvedValue([correction, ocr1, ocr2]);
  await userEvent.click(
    screen.getByRole('button', { name: 'Обновить историю, сохранив мой текст' }),
  );
  await waitFor(() => expect(api.allResults).toHaveBeenCalledTimes(2));
  expect(await ready()).toHaveValue('Мой несохранённый текстъ');
  await userEvent.selectOptions(
    screen.getByRole('combobox', { name: 'История версий' }),
    correction.id,
  );
  expect(screen.getByRole('dialog')).toBeVisible();
  await userEvent.click(screen.getByRole('button', { name: 'Остаться' }));
  expect(await ready()).toHaveValue('Мой несохранённый текстъ');
  await userEvent.selectOptions(
    screen.getByRole('combobox', { name: 'История версий' }),
    correction.id,
  );
  await userEvent.click(screen.getByRole('button', { name: 'Продолжить без сохранения' }));
  expect(await ready()).toHaveValue('Ручная правка');
});
it('blocks page switching, router navigation and unload while text is unsaved', async () => {
  const router = show();
  fireEvent.change(await edit(), { target: { value: 'Не сохранено' } });
  await userEvent.selectOptions(
    screen.getByRole('combobox', { name: 'Версия для страницы 2' }),
    ocr2.id,
  );
  expect(await ready()).toHaveValue('Не сохранено');
  expect(screen.getByRole('button', { name: 'Повторно извлечь сведения' })).toBeDisabled();
  const event = new Event('beforeunload', { cancelable: true });
  window.dispatchEvent(event);
  expect(event.defaultPrevented).toBe(true);
  await userEvent.click(screen.getByRole('button', { name: 'Следующая →' }));
  expect(screen.getByRole('dialog')).toBeVisible();
  await userEvent.click(screen.getByRole('button', { name: 'Остаться' }));
  expect(screen.getByText('Оригинал страницы 1')).toBeVisible();
  await userEvent.click(screen.getByRole('link', { name: 'В каталог' }));
  expect(router.state.location.pathname).toBe('/');
  expect(screen.getByRole('dialog')).toBeVisible();
  await userEvent.click(screen.getByRole('button', { name: 'Остаться' }));
  expect(await ready()).toHaveValue('Не сохранено');
  await userEvent.click(screen.getByRole('link', { name: 'В каталог' }));
  await userEvent.click(screen.getByRole('button', { name: 'Продолжить без сохранения' }));
  expect(router.state.location.pathname).toBe('/elsewhere');
  expect(await ready()).toHaveValue((ocr1.payload.data as { text: string }).text);
  const afterDiscard = new Event('beforeunload', { cancelable: true });
  window.dispatchEvent(afterDiscard);
  expect(afterDiscard.defaultPrevented).toBe(false);
});
it('reuses correction_id after uncertain network acknowledgement and prevents simultaneous saves', async () => {
  const save = vi.spyOn(api, 'correct').mockRejectedValue(new ApiError(0));
  show();
  fireEvent.change(await edit(), { target: { value: 'Правка' } });
  await userEvent.click(screen.getByRole('button', { name: 'Сохранить новую версию' }));
  await screen.findByRole('alert');
  const id = save.mock.calls[0][2].correction_id;
  let finish!: (value: Artifact) => void;
  save.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
  );
  fireEvent.click(screen.getByRole('button', { name: 'Сохранить новую версию' }));
  fireEvent.click(screen.getByRole('button', { name: 'Сохраняем…' }));
  expect(save).toHaveBeenCalledTimes(2);
  expect(save.mock.calls[1][2].correction_id).toBe(id);
  await act(async () => finish({ ...correction, payload: { data: { text: 'Правка' } } }));
});
it('sends a selected text version for every page and displays the new queued job', async () => {
  vi.mocked(api.allResults).mockResolvedValue([correction, ocr1, ocr2]);
  const process = vi
    .spyOn(api, 'reprocess')
    .mockResolvedValue({ ...job, id: 'new-job', kind: 'extraction' });
  show();
  await ready();
  await userEvent.selectOptions(
    screen.getByRole('combobox', { name: 'Версия для страницы 2' }),
    ocr2.id,
  );
  await userEvent.click(screen.getByRole('button', { name: 'Повторно извлечь сведения' }));
  await waitFor(() =>
    expect(process).toHaveBeenCalledWith(
      'doc-1',
      [correction.id, ocr2.id],
      expect.any(AbortSignal),
    ),
  );
  expect(await screen.findByText(/Повторное извлечение поставлено в очередь/)).toBeVisible();
  expect(screen.queryByText('new-job')).not.toBeInTheDocument();
});
it('does not enqueue an incomplete document and shows absence/error states', async () => {
  vi.mocked(api.allResults).mockResolvedValue([ocr1]);
  const process = vi.spyOn(api, 'reprocess');
  show();
  await ready();
  expect(screen.getByRole('button', { name: 'Повторно извлечь сведения' })).toBeDisabled();
  await userEvent.click(screen.getByRole('button', { name: 'Следующая →' }));
  expect(await screen.findByText('Для этой страницы пока нет распознанного текста')).toBeVisible();
  expect(process).not.toHaveBeenCalled();
});
it('refuses a reprocess preflight when a page was added elsewhere', async () => {
  const process = vi.spyOn(api, 'reprocess');
  vi.mocked(api.document).mockResolvedValue({
    ...multipage,
    pages: [...multipage.pages, { ...multipage.pages[0], id: 'new-page', page_number: 3 }],
  });
  show();
  await ready();
  await userEvent.click(screen.getByRole('button', { name: 'Повторно извлечь сведения' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Состав страниц изменился');
  expect(process).not.toHaveBeenCalled();
});

it('enters manual editing explicitly and cancels without saving or blocking navigation', async () => {
  const save = vi.spyOn(api, 'correct');
  show();
  const original = (ocr1.payload.data as { text: string }).text;
  expect(await ready()).toHaveAttribute('readonly');
  const textarea = await edit();
  expect(textarea).toHaveFocus();
  fireEvent.change(textarea, { target: { value: 'Несохранённая правка' } });
  await userEvent.click(screen.getByRole('button', { name: 'Отменить редактирование' }));
  expect(await ready()).toHaveValue(original);
  expect(await ready()).toHaveAttribute('readonly');
  expect(screen.getByRole('button', { name: 'Вписать текст' })).toHaveFocus();
  expect(save).not.toHaveBeenCalled();
  const event = new Event('beforeunload', { cancelable: true });
  window.dispatchEvent(event);
  expect(event.defaultPrevented).toBe(false);
  await userEvent.click(screen.getByRole('button', { name: 'Следующая →' }));
  expect(await ready()).toHaveValue('Страница вторая');
});

it('does not open a structured edit against the previous extraction while refresh or queued work is pending', async () => {
  const prior: StructuredResult = {
    ...structured,
    pages: [{ ...structured.pages[0], artifact_version_id: 'prior-extraction' }],
  };
  const fresh: StructuredResult = {
    ...prior,
    pages: [{ ...prior.pages[0], artifact_version_id: 'fresh-extraction' }],
  };
  vi.mocked(api.structured).mockResolvedValue(prior);
  show();
  const editing = await screen.findByTestId('structured-edit');
  await waitFor(() => expect(editing).toBeEnabled());
  expect(editing).toHaveTextContent('prior-extraction');
  const queued = { ...job, kind: 'extraction' as const, status: 'queued' as const };
  vi.mocked(api.jobs).mockResolvedValue([queued]);
  await userEvent.click(screen.getByRole('button', { name: 'Обновить историю' }));
  await waitFor(() => expect(editing).toBeDisabled());
  expect(editing).toHaveTextContent('prior-extraction');

  let complete!: (result: StructuredResult) => void;
  const response = new Promise<StructuredResult>((resolve) => {
    complete = resolve;
  });
  vi.mocked(api.structured).mockImplementation(() => response);
  vi.mocked(api.jobs).mockResolvedValue([{ ...queued, status: 'completed' }]);
  await userEvent.click(screen.getByRole('button', { name: 'Обновить историю' }));
  await waitFor(() =>
    expect(vi.mocked(api.structured).mock.calls.length).toBeGreaterThanOrEqual(3),
  );
  expect(editing).toBeDisabled();
  expect(editing).toHaveTextContent('prior-extraction');
  await act(async () => complete(fresh));
  await waitFor(() => expect(editing).toBeEnabled());
  expect(editing).toHaveTextContent('fresh-extraction');
});
