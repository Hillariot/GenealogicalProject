import { useEffect, useRef, useState } from 'react';
import { errorText } from '../api/client';

// Keyed rendering hides a previous query immediately; late responses never replace newer data.
export function useRequest<T>(key: string, load: (signal: AbortSignal) => Promise<T>) {
  const loader = useRef(load);
  loader.current = load;
  const [reload, setReload] = useState(0);
  const [state, setState] = useState<{ key: string; data?: T; error?: string }>({ key: '' });
  useEffect(() => {
    const controller = new AbortController();
    setState({ key });
    void loader
      .current(controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setState({ key, data });
      })
      .catch((error) => {
        if (!controller.signal.aborted) setState({ key, error: errorText(error) });
      });
    return () => controller.abort();
  }, [key, reload]);
  const current = state.key === key ? state : { key };
  return {
    ...current,
    loading: current.data === undefined && !current.error,
    retry: () => setReload((value) => value + 1),
  };
}
