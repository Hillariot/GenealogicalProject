import { useRef, useState, type FormEvent } from 'react';
import { Navigate } from 'react-router-dom';
import { useAuth } from '../auth/AuthProvider';
import { errorText } from '../api/client';
import { BrandIcon } from '../components/BrandIcon';
import { ErrorBox } from '../components/common';
export function Login() {
  const { user, notice, login } = useAuth();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const lock = useRef(false);
  const [copyNotice, setCopyNotice] = useState('');
  const [copying, setCopying] = useState(false);
  const supportEmail = 'support@barbarisnetwork.com';
  async function copySupportEmail() {
    setCopyNotice('');
    setCopying(true);
    try {
      await navigator.clipboard.writeText(supportEmail);
      setCopyNotice('Адрес скопирован в буфер обмена.');
    } catch {
      setCopyNotice('Не удалось скопировать адрес. Выделите и скопируйте его вручную.');
    } finally {
      setCopying(false);
    }
  }
  if (user) return <Navigate to="/documents" replace />;
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (lock.current) return;
    lock.current = true;
    const form = event.currentTarget;
    const data = new FormData(form);
    setBusy(true);
    setError('');
    try {
      await login(String(data.get('login')), String(data.get('password')));
    } catch (error) {
      setError(errorText(error));
    } finally {
      const password = form.elements.namedItem('password');
      if (password instanceof HTMLInputElement) password.value = '';
      setBusy(false);
      lock.current = false;
    }
  }
  return (
    <main className="login-page">
      <section className="login-story">
        <div className="brand">
          <BrandIcon />
          ИСТОКИ
        </div>
        <div>
          <p className="eyebrow">РАБОЧЕЕ ПРОСТРАНСТВО ИССЛЕДОВАТЕЛЯ</p>
          <h1>
            История семьи <br />
            начинается <br />
            <em>с документа.</em>
          </h1>
          <p>
            Сохраняйте первоисточники, собирайте архив <br />и следите за обработкой исторических
            записей.
          </p>
        </div>
        <small>Бережно к прошлому. Внимательно к источникам.</small>
      </section>
      <section className="login-panel">
        <div className="login-card">
          <p className="eyebrow">ДОБРО ПОЖАЛОВАТЬ</p>
          <h2>Вход в архив</h2>
          <p className="muted">Используйте учётную запись, выданную администратором.</p>
          {notice && (
            <p className="notice" role="status">
              {notice}
            </p>
          )}
          <form onSubmit={submit}>
            <label>
              Логин
              <input
                name="login"
                autoComplete="username"
                maxLength={255}
                required
                disabled={busy}
                autoFocus
              />
            </label>
            <label>
              Пароль
              <input
                name="password"
                type="password"
                autoComplete="current-password"
                required
                maxLength={1024}
                disabled={busy}
              />
            </label>
            {error && <ErrorBox message={error} />}
            <button type="submit" className="primary" disabled={busy}>
              {busy ? 'Входим…' : 'Войти в пространство'}
            </button>
          </form>
          <p className="login-help">
            Нет доступа? Обратитесь:{' '}
            <button
              type="button"
              className="text-button support-email selectable-text"
              onClick={() => void copySupportEmail()}
              disabled={copying}
              title="Скопировать адрес администратора"
            >
              {supportEmail}
            </button>
          </p>
          <p className="copy-notice" role="status">
            {copyNotice}
          </p>
        </div>
      </section>
    </main>
  );
}
