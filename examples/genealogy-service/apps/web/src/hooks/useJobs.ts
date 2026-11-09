import { useEffect, useState } from 'react';
import { api, errorText, isAbort } from '../api/client';
import type { Job } from '../api/types';

export const POLL_MS = 5000;
export function useJobs(documentId: string, revision = 0) {
  const [jobs, setJobs] = useState<Job[] | null>(null);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let failures = 0;
    setJobs(null);
    setError('');
    const poll = async () => {
      try {
        const result = await api.jobs(documentId, controller.signal);
        if (controller.signal.aborted) return;
        setJobs(result);
        setError('');
        failures = 0;
        if (result.some((job) => job.status === 'queued' || job.status === 'running'))
          timer = setTimeout(poll, POLL_MS);
      } catch (error) {
        if (controller.signal.aborted || isAbort(error)) return;
        setError(errorText(error));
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
      }
    };
    void poll();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [documentId, revision, retry]);
  return { jobs, error, refresh: () => setRetry((value) => value + 1) };
}
