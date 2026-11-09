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
        .me()
        .then(setUser)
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
    if (!user) return;
    const timeout = window.setTimeout(
      expire,
      Math.max(0, Math.min(2147483647, Date.parse(expiresAt) - Date.now())),
    );
    const controller = new AbortController();
    const refresh = () => {
      void api
        .me(controller.signal)
        .then(setUser)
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
    setUser(null);
    setExpiresAt('');
    setNotice('');
    try {
      await api.logout();
    } catch (error) {
      if (!isAbort(error))
        setNotice(
          'Вы вышли на этом устройстве. Сервер не подтвердил отзыв сессии: ' + errorText(error),
        );
    }
  };
  return <Context.Provider value={{ user, notice, login, logout }}>{children}</Context.Provider>;
}
export function useAuth() {
  const value = useContext(Context);
  if (!value) throw new Error('AuthProvider required');
  return value;
}
