import { act, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { api } from '../src/api/client';
import { Jobs } from '../src/components/Jobs';
import { JobFeedback } from '../src/components/Jobs';
import { POLL_MS } from '../src/hooks/useJobs';
import { job } from './fixtures';
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});
const flush = async () => {
  await act(async () => {
    await Promise.resolve();
  });
};

it('translates unavailable extraction service errors and preserves useful next actions', () => {
  render(
    <JobFeedback
      job={{
        ...job,
        status: 'failed',
        error: 'Qwen server is not configured or temporarily unavailable',
      }}
    />,
  );
  expect(screen.getByRole('alert')).toHaveTextContent('Распознанный текст сохранён');
  expect(screen.getByRole('alert')).toHaveTextContent('Повторите обработку позже');
  expect(screen.queryByText(/Qwen|extraction/)).not.toBeInTheDocument();
});
it('polls queued/running jobs serially, stops on completion and labels only the stage complete', async () => {
  vi.useFakeTimers();
  const fetch = vi
    .spyOn(api, 'jobs')
    .mockResolvedValueOnce([job])
    .mockResolvedValueOnce([{ ...job, status: 'running', stage: 'recognizing' }])
    .mockResolvedValue([{ ...job, status: 'completed', stage: 'recognition_completed' }]);
  render(<Jobs documentId="doc-1" />);
  await flush();
  expect(screen.getByText('В очереди')).toBeVisible();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(POLL_MS);
  });
  expect(screen.getByText('Выполняется')).toBeVisible();
  expect(screen.getByText(/Текущий этап: Распознавание/)).toBeVisible();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(POLL_MS);
  });
  expect(screen.getByText('Этап завершён')).toBeVisible();
  expect(screen.getByText(/Распознавание текста и извлечение сведений/)).toBeVisible();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(POLL_MS * 5);
  });
  expect(fetch).toHaveBeenCalledTimes(3);
});
it('aborts requests and timers on route unmount', async () => {
  vi.useFakeTimers();
  const fetch = vi.spyOn(api, 'jobs').mockResolvedValue([job]);
  const { unmount } = render(<Jobs documentId="doc-1" />);
  await flush();
  const signal = fetch.mock.calls[0][1];
  unmount();
  expect(signal?.aborted).toBe(true);
  await act(async () => {
    await vi.advanceTimersByTimeAsync(POLL_MS * 4);
  });
  expect(fetch).toHaveBeenCalledOnce();
});
it('does not poll failed, completed, or absent jobs', async () => {
  vi.useFakeTimers();
  const fetch = vi
    .spyOn(api, 'jobs')
    .mockResolvedValue([{ ...job, status: 'failed', error: 'PROCESSING_FAILED' }]);
  render(<Jobs documentId="doc-1" />);
  await flush();
  expect(screen.getByText('Ошибка')).toBeVisible();
  expect(screen.getByRole('alert')).toHaveTextContent('Не удалось завершить обработку');
  await act(async () => {
    await vi.advanceTimersByTimeAsync(POLL_MS * 3);
  });
  expect(fetch).toHaveBeenCalledOnce();
});
it('retains an error message and retries transient failures with bounded backoff', async () => {
  vi.useFakeTimers();
  const fetch = vi.spyOn(api, 'jobs').mockRejectedValue(new Error('Временно недоступно'));
  render(<Jobs documentId="doc-1" />);
  await flush();
  expect(screen.getByRole('alert')).toHaveTextContent('Временно недоступно');
  await act(async () => {
    await vi.advanceTimersByTimeAsync(120000);
  });
  expect(fetch).toHaveBeenCalledTimes(4);
});

it('reports counts without claiming completion when the analysis is partial', () => {
  render(
    <JobFeedback
      job={{
        ...job,
        status: 'failed',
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
          completed: 2,
          total: 2,
          chars: 200,
          covered: 200,
          candidates: 6,
          checked_people: 6,
          checked_claims: 17,
          final_mentions: 4,
          final_facts: 3,
          final_links: 2,
          mentions: 5,
          mass_absent: 1,
          reason_counts: {
            absent: 13,
            ambiguous: 0,
            contradiction: 0,
            identity_absent: 1,
            identity_ambiguous: 0,
            invalid_json: 0,
            schema_violation: 0,
            semantic_relation_id: 0,
            unknown_participant: 1,
            ambiguous_participant: 0,
            invalid_reference: 0,
            unconfirmed_relation: 2,
            incomplete_participants: 0,
            prior_conflict: 0,
          },
          metrics: {
            generation_calls: 2,
            generation_seconds: 90,
            busy_seconds: 94,
            wait_seconds: 2,
            retries: 1,
          },
          links: 2,
          facts: 4,
          restored: 1,
          restored_completed: 1,
          retry_pending: 0,
          active_seconds: 200,
          active_seconds_partial: true,
          exhausted_reason: 'tokens',
          available: 1,
          cycles: 2,
          stalls: 0,
          calls: 2,
          tokens: 300,
          seconds: 930,
        },
      }}
    />,
  );
  const progress = screen.getByRole('status');
  expect(progress).toHaveTextContent('Часть сведений требует проверки');
  expect(progress).toHaveTextContent('Проверено фрагментов страницы 2 из 2');
  expect(progress).toHaveTextContent('Покрыто символов 200 из 200');
  expect(progress).toHaveTextContent('Без доказательств 13');
  expect(progress).toHaveTextContent('Неизвестных участников 1');
  expect(progress).toHaveTextContent('Неподтверждённых связей 2');
  expect(progress).toHaveTextContent('После объединения на странице — упоминаний 4, фактов 3');
  expect(progress).toHaveTextContent('Проверьте формат записей');
  expect(progress).toHaveTextContent('Повторных попыток генерации 1');
  expect(progress).toHaveTextContent('Восстановлено записей 1');
  expect(progress).toHaveTextContent('Из них завершённых фрагментов 1');
  expect(progress).toHaveTextContent('Ожидают повторной обработки 0');
  expect(progress).toHaveTextContent('Активное время не менее 200 с');
  expect(progress).toHaveTextContent('С первого запуска 930 с');
  expect(progress).toHaveTextContent('Для повторной обработки исчерпан лимит токенов');
  expect(progress).not.toHaveTextContent('100%');
});

it.each(['4.0', '4.1', '4.2'] as const)(
  'shows Semantic %s coverage and safe review ranges',
  (engine) => {
    render(
      <JobFeedback
        job={{
          ...job,
          status: 'completed',
          semantic_outcome: 'completed_with_review',
          semantic_progress: {
            engine,
            verification:
              engine === '4.2'
                ? {
                    candidates: 8,
                    neural_confirmed: 4,
                    rejected: 1,
                    uncertain: 2,
                    technical_recovered: 1,
                    review_calls: 2,
                    review_success: 1,
                    additional_proposed: 0,
                    new_evidence: 0,
                    generation_limit: 1,
                    context_limit: 0,
                    review_limit: 0,
                    malformed: 0,
                    unavailable: 0,
                    generation_uncertain: 0,
                    source_veto: 0,
                    missing_votes: 0,
                    conflicting_votes: 0,
                    reference: 0,
                    shape: 0,
                    invalid_quote: 0,
                    unsupported: 0,
                  }
                : null,
            model_nodes: [
              {
                generation_calls: 2,
                tokenization_seconds: 0.4,
                generation_seconds: 5,
                prompt_tokens: 321,
                completion_tokens: 12,
                errors: 0,
              },
            ],
            cpu_layout_seconds: 0,
            v4_submitted_chars: 0,
            verified_chars: 0,
            submitted_chars: 0,
            analyzed_chars: 200,
            unfinished_windows: 0,
            unconfirmed_claims: 0,
            needs_review: 1,
            restored_tasks: 0,
            v4_rejected: 0,
            review_items: [{ kind: 'conflict', start: 31, end: 84 }],
            phase: 'completed',
            completed: 2,
            total: 2,
            chars: 200,
            covered: 200,
            candidates: 6,
            checked_people: 6,
            checked_claims: 17,
            final_mentions: 4,
            final_facts: 3,
            final_links: 2,
            mentions: 5,
            mass_absent: 1,
            reason_counts: {
              absent: 13,
              ambiguous: 0,
              contradiction: 0,
              identity_absent: 1,
              identity_ambiguous: 0,
              invalid_json: 0,
              schema_violation: 0,
              semantic_relation_id: 0,
              unknown_participant: 1,
              ambiguous_participant: 0,
              invalid_reference: 0,
              unconfirmed_relation: 2,
              incomplete_participants: 0,
              prior_conflict: 0,
            },
            metrics: {
              generation_calls: 2,
              generation_seconds: 90,
              busy_seconds: 94,
              wait_seconds: 2,
              retries: 1,
            },
            links: 2,
            facts: 4,
            restored: 1,
            restored_completed: 1,
            retry_pending: 0,
            active_seconds: 200,
            active_seconds_partial: true,
            exhausted_reason: 'tokens',
            available: 1,
            cycles: 2,
            stalls: 0,
            calls: 2,
            tokens: 300,
            seconds: 930,
          },
        }}
      />,
    );
    expect(screen.getByText(/есть вопросы для проверки/)).toHaveTextContent('Semantic ' + engine);
    if (engine === '4.2') {
      expect(screen.getByText(/восстановлено по источнику после сбоя 1/)).toBeInTheDocument();
      expect(screen.getByText(/входных токенов 321/)).toBeInTheDocument();
    }
    expect(screen.getByText(/разобрано 200 из 200/)).toBeInTheDocument();
    expect(screen.getByText(/Без замечаний обработано 0 символов/)).toBeInTheDocument();
    expect(screen.queryByText(/Проверено фрагментов страницы/)).not.toBeInTheDocument();
    expect(screen.getByText(/31–84/)).toBeInTheDocument();
  },
);
