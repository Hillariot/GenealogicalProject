import { useEffect, useState } from 'react';
import { api, ApiError, errorText, isAbort } from '../api/client';
import type { Job } from '../api/types';

export const POLL_MS = 5000;
export function useJobs(documentId: string, revision = 0) {
  const [state, setState] = useState<{ id: string; jobs: Job[] | null; error: string }>({
    id: '',
    jobs: null,
    error: '',
  });
  const { jobs, error } = state.id === documentId ? state : { jobs: null, error: '' };
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let failures = 0;
    let polling = false;
    const poll = async () => {
      if (polling || controller.signal.aborted) return;
      clearTimeout(timer);
      polling = true;
      try {
        const result = await api.jobs(documentId, controller.signal);
        if (controller.signal.aborted) return;
        setState((previous) => {
          const known = new Map(
            (previous.id === documentId ? previous.jobs : [])?.map((job) => [job.id, job]),
          );
          return {
            id: documentId,
            error: '',
            jobs: result.map((job) => {
              const old = known.get(job.id);
              return old && JSON.stringify(old) === JSON.stringify(job) ? old : job;
            }),
          };
        });
        failures = 0;
        if (result.some((job) => job.status === 'queued' || job.status === 'running'))
          timer = setTimeout(poll, POLL_MS);
      } catch (error) {
        if (controller.signal.aborted || isAbort(error)) return;
        const denied = error instanceof ApiError && [401, 403, 404].includes(error.status);
        setState((previous) => ({
          id: documentId,
          jobs: !denied && previous.id === documentId ? previous.jobs : null,
          error: errorText(error),
        }));
        failures += 1;
        // Bounded backoff; permission/session errors require an explicit refresh or sign-in.
        if (
          !(
            error instanceof Error &&
            'status' in error &&
            [401, 403, 404].includes(Number(error.status))
          ) &&
          failures < 4
        )
          timer = setTimeout(poll, Math.min(POLL_MS * 2 ** failures, 30000));
      } finally {
        polling = false;
      }
    };
    void poll();
    window.addEventListener('focus', poll);
    return () => {
      controller.abort();
      clearTimeout(timer);
      window.removeEventListener('focus', poll);
    };
  }, [documentId, revision, retry]);
  return { jobs, error, refresh: () => setRetry((value) => value + 1) };
}
