import { act, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { api } from '../src/api/client';
import { Jobs } from '../src/components/Jobs';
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
  expect(screen.getByText('recognizing')).toBeVisible();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(POLL_MS);
  });
  expect(screen.getByText('Этап завершён')).toBeVisible();
  expect(screen.getByText(/Полный цикл.*ещё не завершён/)).toBeVisible();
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
  expect(screen.getByRole('alert')).toHaveTextContent('PROCESSING_FAILED');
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
