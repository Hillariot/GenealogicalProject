import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Link, createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { App } from '../src/App';
import { api } from '../src/api/client';
import { document, json, researcher, viewer } from './fixtures';
import type { User } from '../src/api/types';
afterEach(() => {
  vi.useRealTimers();
  api.clearSession();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});
function transportFor(user: User, expiresIn = 3600000) {
  const transport = vi.fn<typeof fetch>().mockImplementation(async (url, init) => {
    const path = String(url);
    if (path.endsWith('/auth/login'))
      return json({
        access_token: 'ephemeral-token',
        expires_at: new Date(Date.now() + expiresIn).toISOString(),
        token_type: 'bearer',
        user,
      });
    if (path.endsWith('/auth/me')) return json(user);
    if (path.endsWith('/auth/logout')) return new Response(null, { status: 204 });
    if (path.includes('/jobs')) return json([]);
    if (path.includes('/documents?')) return json({ items: [], total: 0, offset: 0, limit: 10 });
    if (path.endsWith('/documents') && init?.method === 'POST') return json(document, 201);
    if (path.endsWith('/documents/' + document.id)) return json(document);
    throw new Error('Unexpected request: ' + path);
  });
  vi.stubGlobal('fetch', transport);
  return transport;
}
function start(path = '/documents') {
  const router = createMemoryRouter(
    [
      {
        path: '*',
        element: (
          <>
            <Link to="/documents/new">Проверить доступ</Link>
            <App />
          </>
        ),
      },
    ],
    { initialEntries: [path] },
  );
  render(<RouterProvider router={router} />);
}
async function signIn() {
  await userEvent.type(screen.getByLabelText('Логин'), 'user');
  await userEvent.type(screen.getByLabelText('Пароль'), 'password');
  await userEvent.click(screen.getByRole('button', { name: /Войти в пространство/ }));
}
it('protects direct links and denies a viewer upload route after login', async () => {
  transportFor(viewer);
  start('/documents/new');
  expect(screen.getByRole('heading', { name: 'Вход в архив' })).toBeVisible();
  await signIn();
  expect(await screen.findByText('Начните с первого документа')).toBeVisible();
  expect(screen.getByText('Наблюдатель')).toBeVisible();
  await userEvent.click(screen.getByRole('link', { name: 'Проверить доступ' }));
  expect(screen.getByRole('heading', { name: 'Просмотр без загрузки' })).toBeVisible();
  expect(screen.queryByRole('form')).not.toBeInTheDocument();
  expect(screen.queryByRole('link', { name: /Загрузить документ/ })).not.toBeInTheDocument();
});
it('researcher can upload through client and reach the saved document card', async () => {
  const transport = transportFor(researcher);
  start();
  await signIn();
  await screen.findByRole('heading', { name: 'Архив документов' });
  const links = screen.getAllByRole('link', { name: /Загрузить документ/ });
  await userEvent.click(links[links.length - 1]);
  await userEvent.upload(
    screen.getByLabelText(/Скан документа/),
    new File(['png'], 'scan.png', { type: 'image/png' }),
  );
  await userEvent.type(screen.getByLabelText('Название документа'), document.title);
  fireEvent.submit(screen.getByRole('form'));
  // The document route commits after navigation and its own authenticated request.
  expect(
    await screen.findByRole('heading', { name: document.title }, { timeout: 5000 }),
  ).toBeVisible();
  expect(screen.getByText('Добавить страницу', { selector: 'summary' })).toBeVisible();
  const upload = transport.mock.calls.find(
    ([url, init]) => String(url).endsWith('/documents') && init?.method === 'POST',
  );
  expect(new Headers(upload?.[1]?.headers).get('Authorization')).toBe('Bearer ephemeral-token');
});
it('clears protected UI and redirects to login on a 401', async () => {
  const transport = transportFor(researcher);
  start();
  await signIn();
  await screen.findByText('Начните с первого документа');
  transport.mockResolvedValueOnce(json({}, 401));
  await act(async () => {
    window.dispatchEvent(new Event('focus'));
  });
  expect(await screen.findByRole('heading', { name: 'Вход в архив' })).toBeVisible();
  expect(screen.getByText('Сессия завершена. Войдите снова.')).toBeVisible();
});
it('revokes the session on logout and removes the archive immediately', async () => {
  const transport = transportFor(researcher);
  start();
  await signIn();
  await screen.findByText('Начните с первого документа');
  await userEvent.click(screen.getByRole('button', { name: 'Выйти' }));
  expect(await screen.findByRole('heading', { name: 'Вход в архив' })).toBeVisible();
  await waitFor(() =>
    expect(transport.mock.calls.some(([url]) => String(url).endsWith('/auth/logout'))).toBe(true),
  );
});
it('shows generic invalid-credentials errors and clears password', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(json({ error: 'Invalid credentials or session' }, 401)),
  );
  start();
  await signIn();
  expect(await screen.findByRole('alert')).toHaveTextContent('Неверный логин или пароль.');
  expect(screen.getByLabelText('Пароль')).toHaveValue('');
});

it('expires at the server-provided deadline without waiting for another API request', async () => {
  vi.useFakeTimers();
  transportFor(researcher, 1000);
  start();
  fireEvent.change(screen.getByLabelText('Логин'), { target: { value: 'user' } });
  fireEvent.change(screen.getByLabelText('Пароль'), { target: { value: 'password' } });
  await act(async () => {
    fireEvent.submit(screen.getByRole('button', { name: /Войти в пространство/ }).closest('form')!);
  });
  expect(screen.getByRole('heading', { name: 'Архив документов' })).toBeVisible();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(1100);
  });
  expect(screen.getByRole('heading', { name: 'Вход в архив' })).toBeVisible();
  expect(screen.getByText('Сессия завершена. Войдите снова.')).toBeVisible();
});

it('keeps actual spaces between login headline words when mobile hides line breaks', () => {
  transportFor(researcher);
  start('/login');
  expect(screen.getByRole('heading', { level: 1 }).textContent).toBe(
    'История семьи начинается с документа.',
  );
  const icon = window.document.querySelector<HTMLImageElement>('.brand-icon');
  expect(icon?.getAttribute('src')).toMatch(/istoki\.svg$/);
});
