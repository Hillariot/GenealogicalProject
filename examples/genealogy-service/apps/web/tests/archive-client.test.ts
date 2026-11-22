import { expect, it, vi } from 'vitest';
import { ApiClient } from '../src/api/client';
import { emptyFilters, searchRequest } from '../src/api/archiveSearch';
import { json, researcher } from './fixtures';
import { archiveResponse } from './archive-fixtures';
it('sends the C-03.6 POST through ApiClient with Bearer only in the header', async () => {
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(
      json({ access_token: 'private-session', expires_at: '2099-01-01T00:00:00Z' }),
    )
    .mockResolvedValueOnce(json(researcher))
    .mockResolvedValue(json(archiveResponse));
  const client = new ApiClient(fetcher);
  await client.login('researcher', 'password');
  const c = new AbortController();
  const body = searchRequest({ ...emptyFilters, text: 'Петров' });
  expect(await client.archiveSearch(body, c.signal)).toEqual(archiveResponse);
  expect(fetcher).toHaveBeenCalledTimes(3);
  const [url, init] = fetcher.mock.calls[2];
  expect(url).toBe('/api/v1/archive-search');
  expect(url).not.toContain('private-session');
  expect(init.method).toBe('POST');
  expect(new Headers(init.headers).get('Authorization')).toBe('Bearer private-session');
  expect(JSON.parse(init.body)).toEqual(body);
  expect(init).toMatchObject({ cache: 'no-store', credentials: 'omit', redirect: 'error' });
});
it.each([401, 403, 409, 422, 503])(
  'propagates search status %s without fabricating a successful response',
  async (status) => {
    const f = vi
      .fn()
      .mockResolvedValueOnce(json({ access_token: 'session', expires_at: '2099-01-01T00:00:00Z' }))
      .mockResolvedValueOnce(json(researcher))
      .mockResolvedValue(json({ error: 'internal SQL and secrets must not be displayed' }, status));
    const c = new ApiClient(f);
    await c.login('researcher', 'password');
    const expired = vi.fn();
    const forbidden = vi.fn();
    c.onExpired = expired;
    c.onForbidden = forbidden;
    await expect(
      c.archiveSearch(searchRequest({ ...emptyFilters, text: 'Петров' })),
    ).rejects.toMatchObject({ status });
    expect(expired).toHaveBeenCalledTimes(status === 401 ? 1 : 0);
    expect(forbidden).toHaveBeenCalledTimes(status === 403 ? 1 : 0);
  },
);
it('reports network failures and aborts a pending search on session change', async () => {
  const f = vi
    .fn()
    .mockResolvedValueOnce(json({ access_token: 'session', expires_at: '2099-01-01T00:00:00Z' }))
    .mockResolvedValueOnce(json(researcher))
    .mockRejectedValueOnce(new TypeError('fetch failed'));
  const c = new ApiClient(f);
  await c.login('researcher', 'password');
  const body = searchRequest({ ...emptyFilters, text: 'Петров' });
  await expect(c.archiveSearch(body)).rejects.toMatchObject({ status: 0 });
  f.mockImplementationOnce(
    (_url, init) =>
      new Promise((_done, reject) =>
        init.signal.addEventListener('abort', () =>
          reject(new DOMException('aborted', 'AbortError')),
        ),
      ),
  );
  const pending = c.archiveSearch(body);
  c.clearSession();
  await expect(pending).rejects.toMatchObject({ name: 'AbortError' });
});
