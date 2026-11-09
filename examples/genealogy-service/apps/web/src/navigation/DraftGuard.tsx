import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { useBlocker } from 'react-router-dom';
import { useAuth } from '../auth/AuthProvider';

type Guard = {
  dirty: boolean;
  track: (source: string, dirty: boolean) => void;
  discardRevision: number;
  setDirty: (value: boolean) => void;
  request: (action: () => void) => void;
};
const Context = createContext<Guard | null>(null);
export function DraftGuardProvider({ children }: { children: ReactNode }) {
  const [sources, setSources] = useState<Record<string, boolean>>({});
  const track = useCallback(
    (source: string, value: boolean) =>
      setSources((previous) => {
        if (!!previous[source] === value) return previous;
        const next = { ...previous };
        if (value) next[source] = true;
        else delete next[source];
        return next;
      }),
    [],
  );
  const setDirty = useCallback((value: boolean) => track('ocr', value), [track]);
  const dirty = Object.values(sources).some(Boolean);
  const [discardRevision, setDiscardRevision] = useState(0);
  const [pending, setPending] = useState<(() => void) | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const { user } = useAuth();
  const blocker = useBlocker(dirty && !!user);
  const blocked = blocker.state === 'blocked';
  const shown = blocked || pending !== null;
  const request = useCallback(
    (action: () => void) => {
      if (dirty) setPending(() => action);
      else action();
    },
    [dirty],
  );
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = '';
    };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);
  useEffect(() => {
    if (shown && !dialog.current?.open) dialog.current?.showModal();
    if (!shown && dialog.current?.open) dialog.current?.close();
  }, [shown]);
  const stay = () => {
    if (blocked) blocker.reset();
    setPending(null);
  };
  const discard = () => {
    setSources({});
    setDiscardRevision((value) => value + 1);
    if (blocked) blocker.proceed();
    const action = pending;
    setPending(null);
    action?.();
  };
  return (
    <Context.Provider value={{ dirty, discardRevision, setDirty, track, request }}>
      {children}
      <dialog
        className="draft-dialog"
        ref={dialog}
        aria-labelledby="draft-title"
        onCancel={(event) => {
          event.preventDefault();
          stay();
        }}
      >
        <h2 id="draft-title">Есть несохранённые изменения</h2>
        <p>Изменения ещё не сохранены на сервере. Если продолжить, они будут потеряны.</p>
        <div className="dialog-actions">
          <button onClick={stay} autoFocus>
            Остаться
          </button>
          <button className="danger-button" onClick={discard}>
            Продолжить без сохранения
          </button>
        </div>
      </dialog>
    </Context.Provider>
  );
}
export function useDraftGuard() {
  const value = useContext(Context);
  if (!value) throw new Error('DraftGuardProvider required');
  return value;
}
