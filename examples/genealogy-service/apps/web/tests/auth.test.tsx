import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Link, createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { App } from '../src/App';
import { api } from '../src/api/client';
import { archiveResponse } from './archive-fixtures';
import { document, json, researcher, viewer } from './fixtures';
import type { User } from '../src/api/types';
afterEach(() => {
  vi.useRealTimers();
  api.clearSession();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});
function transportFor(user: User, expiresIn = 3600000) {
  let signedIn = false;
  const transport = vi.fn<typeof fetch>().mockImplementation(async (url, init) => {
    const path = String(url);
    if (path.endsWith('/auth/session'))
      return signedIn
        ? json({
            user,
            csrf_token: 'csrf-session',
            expires_at: new Date(Date.now() + expiresIn).toISOString(),
          })
        : json({}, 401);
    if (path.endsWith('/auth/login')) {
      signedIn = true;
      return json({
        csrf_token: 'csrf-session',
        expires_at: new Date(Date.now() + expiresIn).toISOString(),
        token_type: 'bearer',
        user,
      });
    }
    if (path.endsWith('/auth/me')) return json(user);
    if (path.endsWith('/auth/logout')) {
      signedIn = false;
      return new Response(null, { status: 204 });
    }
    if (path.endsWith('/archive-search')) return json(archiveResponse);
    if (path.endsWith('/matches/search'))
      return json({
        items: [],
        total: 0,
        limit: 20,
        offset: 0,
        checked_candidates: 0,
        truncated: false,
        query_is_archive_record: false,
      });
    if (path.includes('/mentions?')) return json({ items: [], total: 0, offset: 0, limit: 20 });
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
  return render(<RouterProvider router={router} />);
}
async function signIn() {
  await screen.findByLabelText('Логин');
  await userEvent.type(screen.getByLabelText('Логин'), 'user');
  await userEvent.type(screen.getByLabelText('Пароль'), 'password');
  await userEvent.click(screen.getByRole('button', { name: /Войти в пространство/ }));
}
it('protects direct links and denies a viewer upload route after login', async () => {
  transportFor(viewer);
  start('/documents/new');
  expect(await screen.findByRole('heading', { name: 'Вход в архив' })).toBeVisible();
  await signIn();
  expect(await screen.findByText('Начните с первого документа')).toBeVisible();
  expect(screen.getByText('Просмотр')).toBeVisible();
  await userEvent.click(screen.getByRole('link', { name: 'Проверить доступ' }));
  expect(screen.getByRole('heading', { name: 'Просмотр без загрузки' })).toBeVisible();
  expect(screen.queryByRole('form')).not.toBeInTheDocument();
  expect(screen.queryByRole('link', { name: /Загрузить документ/ })).not.toBeInTheDocument();
});
it('uses the restored viewer session for both searches with CSRF', async () => {
  const transport = transportFor(viewer);
  const initial = start();
  await signIn();
  await screen.findByRole('heading', { name: 'Архив документов' });
  initial.unmount();
  api.clearSession();
  start('/search?text=Петров');
  await userEvent.click(await screen.findByRole('button', { name: 'Найти в архиве' }));
  expect(await screen.findByText('Петровъ Иванъ')).toBeVisible();
  await userEvent.click(screen.getByRole('link', { name: /Каталог персон/ }));
  await userEvent.click(await screen.findByRole('link', { name: 'Генеалогический поиск' }));
  await userEvent.type(screen.getByLabelText('Имя, фамилия или ФИО'), 'Петров Иван');
  await userEvent.click(screen.getByRole('button', { name: 'Найти соответствия' }));
  expect(await screen.findByText('Совпадения не найдены')).toBeVisible();
  for (const endpoint of ['/archive-search', '/matches/search']) {
    const call = transport.mock.calls.find(([url]) => String(url).endsWith(endpoint));
    expect(call?.[1]).toMatchObject({ method: 'POST', credentials: 'same-origin' });
    expect(new Headers(call?.[1]?.headers).get('X-CSRF-Token')).toBe('csrf-session');
  }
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
  expect(new Headers(upload?.[1]?.headers).get('X-CSRF-Token')).toBe('csrf-session');
  expect(upload?.[1]?.credentials).toBe('same-origin');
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
  await act(async () => {
    await Promise.resolve();
  });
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

it('keeps actual spaces between login headline words when mobile hides line breaks', async () => {
  transportFor(researcher);
  start('/login');
  expect((await screen.findByRole('heading', { level: 1 })).textContent).toBe(
    'История семьи начинается с документа.',
  );
  const icon = window.document.querySelector<SVGSVGElement>('svg.brand-icon');
  expect(icon).toBeInTheDocument();
  expect(icon).toHaveAttribute('viewBox', '0 0 48 48');
  expect(icon?.querySelectorAll('circle')).toHaveLength(3);
  expect(icon?.querySelector('path')).toBeInTheDocument();
  expect(icon?.querySelector('image, use')).toBeNull();
});

it('restores the cookie session after reload and reopening without submitting credentials', async () => {
  const transport = transportFor(researcher);
  const first = start();
  await signIn();
  await screen.findByText('Начните с первого документа');
  first.unmount();
  api.clearSession();
  const second = start();
  await screen.findByRole('heading', { name: 'Архив документов' });
  second.unmount();
  api.clearSession();
  start();
  await screen.findByRole('heading', { name: 'Архив документов' });
  expect(transport.mock.calls.filter(([url]) => String(url).endsWith('/auth/login'))).toHaveLength(
    1,
  );
  const restorations = transport.mock.calls.filter(([url]) =>
    String(url).endsWith('/auth/session'),
  );
  expect(restorations).toHaveLength(3);
  expect(restorations.every(([, init]) => init?.credentials === 'same-origin')).toBe(true);
});

it('shows the copyable support address on login after an invalid saved session', async () => {
  transportFor(researcher);
  start();
  const support = await screen.findByRole('button', { name: 'support@barbarisnetwork.com' });
  expect(support).toHaveAttribute('type', 'button');
  expect(screen.getByRole('heading', { name: 'Вход в архив' })).toBeVisible();
});

it('keeps the session available for retry when the server cannot acknowledge logout', async () => {
  const transport = transportFor(researcher);
  start();
  await signIn();
  await screen.findByText('Начните с первого документа');
  transport.mockResolvedValueOnce(json({}, 503));
  await userEvent.click(screen.getByRole('button', { name: 'Выйти' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Не удалось завершить сессию');
  expect(screen.getByRole('button', { name: 'Выйти' })).toBeVisible();
  await userEvent.click(screen.getByRole('button', { name: 'Выйти' }));
  expect(await screen.findByRole('heading', { name: 'Вход в архив' })).toBeVisible();
});

it('refreshes the CSRF token and deadline when another tab replaces the cookie session', async () => {
  const transport = transportFor(researcher);
  start();
  await signIn();
  await screen.findByText('Начните с первого документа');
  const next = {
    user: researcher,
    csrf_token: 'csrf-from-another-tab',
    expires_at: new Date(Date.now() + 7200000).toISOString(),
  };
  transport.mockImplementationOnce(async (url) =>
    String(url).endsWith('/auth/session') ? json(next) : json(researcher),
  );
  await act(async () => {
    window.dispatchEvent(new Event('focus'));
  });
  await api.upload(new FormData());
  const sent = transport.mock.calls.at(-1)!;
  expect(new Headers(sent[1]?.headers).get('X-CSRF-Token')).toBe(next.csrf_token);
  expect(transport.mock.calls.some(([url]) => String(url).endsWith('/auth/session'))).toBe(true);
});

it('copies the support address and announces success only after clipboard confirmation', async () => {
  transportFor(researcher);
  const clipboard = { writeText: vi.fn().mockResolvedValue(undefined) };
  const interaction = userEvent.setup();
  vi.spyOn(navigator.clipboard, 'writeText').mockImplementation(clipboard.writeText);
  start('/login');
  const button = await screen.findByRole('button', { name: 'support@barbarisnetwork.com' });
  await interaction.click(button);
  expect(clipboard.writeText).toHaveBeenCalledExactlyOnceWith('support@barbarisnetwork.com');
  expect(await screen.findByText('Адрес скопирован в буфер обмена.')).toBeVisible();
  expect(screen.getByRole('button', { name: 'Войти в пространство' })).toBeVisible();
});

it('reports denied clipboard access without claiming success and allows retry', async () => {
  transportFor(researcher);
  const clipboard = {
    writeText: vi.fn().mockRejectedValueOnce(new Error('denied')).mockResolvedValue(undefined),
  };
  const interaction = userEvent.setup();
  vi.spyOn(navigator.clipboard, 'writeText').mockImplementation(clipboard.writeText);
  start('/login');
  const button = await screen.findByRole('button', { name: 'support@barbarisnetwork.com' });
  await interaction.click(button);
  expect(await screen.findByText(/Не удалось скопировать адрес/)).toBeVisible();
  expect(screen.queryByText('Адрес скопирован в буфер обмена.')).not.toBeInTheDocument();
  await interaction.click(button);
  expect(await screen.findByText('Адрес скопирован в буфер обмена.')).toBeVisible();
});

it('opens and closes the mobile menu, restores scrolling and navigates to a selected page', async () => {
  transportFor(researcher);
  start();
  await signIn();
  await screen.findByRole('heading', { name: 'Архив документов' });
  const trigger = screen.getByRole('button', { name: 'Открыть меню' });
  expect(trigger).toHaveAttribute('aria-expanded', 'false');
  expect(screen.queryByText('Рабочее пространство / Личный архив')).not.toBeInTheDocument();
  await userEvent.click(trigger);
  let dialog = screen.getByRole('dialog', { name: 'Меню навигации' });
  expect(trigger).toHaveAttribute('aria-expanded', 'true');
  expect(window.document.body.style.overflow).toBe('hidden');
  expect(within(dialog).getByRole('link', { name: 'ИСТОКИ' })).toHaveAttribute(
    'href',
    '/documents',
  );
  expect(
    within(dialog).getByRole('link', { name: 'Генеалогическое дерево' }).querySelector('use'),
  ).toHaveAttribute('href', '/icons.svg#tree');
  await userEvent.click(within(dialog).getByRole('button', { name: 'Закрыть меню' }));
  expect(screen.queryByRole('dialog', { name: 'Меню навигации' })).not.toBeInTheDocument();
  expect(window.document.body.style.overflow).toBe('');
  expect(trigger).toHaveFocus();
  await userEvent.click(trigger);
  dialog = screen.getByRole('dialog', { name: 'Меню навигации' });
  await userEvent.click(within(dialog).getByRole('link', { name: 'Поиск по документам' }));
  expect(
    await screen.findByRole('heading', { name: 'Поиск по историческим документам' }),
  ).toBeVisible();
  expect(trigger).toHaveAttribute('aria-expanded', 'false');
  expect(window.document.body.style.overflow).toBe('');
});

it('closes mobile navigation on Escape cancellation', async () => {
  transportFor(viewer);
  start();
  await signIn();
  await screen.findByRole('heading', { name: 'Архив документов' });
  await userEvent.click(screen.getByRole('button', { name: 'Открыть меню' }));
  const dialog = screen.getByRole('dialog', { name: 'Меню навигации' });
  expect(
    within(dialog).queryByRole('link', { name: 'Загрузить документ' }),
  ).not.toBeInTheDocument();
  fireEvent(dialog, new Event('cancel', { bubbles: false }));
  expect(screen.queryByRole('dialog', { name: 'Меню навигации' })).not.toBeInTheDocument();
  expect(window.document.body.style.overflow).toBe('');
});
