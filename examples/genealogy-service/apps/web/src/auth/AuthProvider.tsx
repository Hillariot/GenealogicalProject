import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react';
import { api, errorText, isAbort } from '../api/client';
import type { User } from '../api/types';

type Auth = {
  user: User | null;
  notice: string;
  login: (login: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
};
const Context = createContext<Auth | null>(null);
export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [expiresAt, setExpiresAt] = useState('');
  const [notice, setNotice] = useState('');
  const [restoring, setRestoring] = useState(true);
  const expire = useCallback(() => {
    api.clearSession();
    setUser(null);
    setExpiresAt('');
    setNotice('Сессия завершена. Войдите снова.');
  }, []);
  useEffect(() => {
    api.onExpired = expire;
    api.onForbidden = () => {
      void api
        .restore()
        .then((session) => {
          setUser(session.user);
          setExpiresAt(session.expiresAt);
        })
        .catch((error) => {
          if (!isAbort(error)) setNotice(errorText(error));
        });
    };
    return () => {
      api.onExpired = undefined;
      api.onForbidden = undefined;
    };
  }, [expire]);
  useEffect(() => {
    const controller = new AbortController();
    void api
      .restore(controller.signal)
      .then((session) => {
        setUser(session.user);
        setExpiresAt(session.expiresAt);
      })
      .catch((error) => {
        if (!isAbort(error)) setNotice(errorText(error));
      })
      .finally(() => {
        if (!controller.signal.aborted) setRestoring(false);
      });
    return () => controller.abort();
  }, []);
  useEffect(() => {
    if (!user) return;
    const timeout = window.setTimeout(
      expire,
      Math.max(0, Math.min(2147483647, Date.parse(expiresAt) - Date.now())),
    );
    const controller = new AbortController();
    const refresh = () => {
      void api
        .restore(controller.signal)
        .then((session) => {
          setUser(session.user);
          setExpiresAt(session.expiresAt);
        })
        .catch((error) => {
          if (!isAbort(error)) setNotice(errorText(error));
        });
    };
    window.addEventListener('focus', refresh);
    return () => {
      clearTimeout(timeout);
      controller.abort();
      window.removeEventListener('focus', refresh);
    };
  }, [user?.id, expiresAt, expire]);
  const login = async (login: string, password: string) => {
    const session = await api.login(login, password);
    setUser(session.user);
    setExpiresAt(session.expiresAt);
    setNotice('');
  };
  const logout = async () => {
    try {
      await api.logout();
      setUser(null);
      setExpiresAt('');
      setNotice('');
    } catch (error) {
      if (!isAbort(error))
        setNotice('Не удалось завершить сессию. Повторите выход: ' + errorText(error));
    }
  };
  if (restoring) return <main role="status">Проверяем сессию…</main>;
  return <Context.Provider value={{ user, notice, login, logout }}>{children}</Context.Provider>;
}
export function useAuth() {
  const value = useContext(Context);
  if (!value) throw new Error('AuthProvider required');
  return value;
}
