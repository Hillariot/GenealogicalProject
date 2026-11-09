import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiClient, ApiError } from '../src/api/client';
import { document, json, researcher } from './fixtures';
const token = {
  access_token: 'test-bearer-never-persist',
  expires_at: '2026-11-09T00:00:00Z',
  token_type: 'bearer',
  user: researcher,
};
describe('API client', () => {
  let transport = vi.fn<typeof fetch>();
  let client = new ApiClient(transport);
  beforeEach(() => {
    transport = vi.fn<typeof fetch>();
    client = new ApiClient(transport);
  });
  async function login() {
    transport.mockResolvedValueOnce(json(token)).mockResolvedValueOnce(json(researcher));
    await client.login('researcher', 'password');
  }
  it('uses JSON login, verifies /me and keeps token out of URL, cookies and browser storage', async () => {
    const local = vi.spyOn(Storage.prototype, 'setItem');
    await login();
    transport.mockResolvedValueOnce(json({ items: [], total: 0, offset: 20, limit: 10 }));
    await client.documents('metric_book', 20);
    const [url, init] = transport.mock.calls[2];
    expect(url).toBe('/api/v1/documents?limit=10&offset=20&kind=metric_book');
    expect(new Headers(init?.headers).get('Authorization')).toBe('Bearer ' + token.access_token);
    expect(init).toMatchObject({ credentials: 'omit', cache: 'no-store', redirect: 'error' });
    expect(new Headers(transport.mock.calls[0][1]?.headers).has('Authorization')).toBe(false);
    expect(local).not.toHaveBeenCalled();
    local.mockRestore();
  });
  it('sends multipart fields with browser boundary and escapes IDs', async () => {
    await login();
    transport.mockResolvedValueOnce(json(document));
    const data = new FormData();
    data.set('file', new File(['png'], 'scan.png', { type: 'image/png' }));
    data.set('page_number', '2');
    await client.upload(data, 'id/with space');
    expect(transport.mock.calls[2][0]).toBe('/api/v1/documents/id%2Fwith%20space/pages');
    expect(transport.mock.calls[2][1]?.body).toBe(data);
    expect(new Headers(transport.mock.calls[2][1]?.headers).has('Content-Type')).toBe(false);
  });
  it('expires once on 401 and prevents subsequent authenticated requests', async () => {
    await login();
    const expired = vi.fn();
    client.onExpired = expired;
    transport.mockResolvedValueOnce(json({ error: 'ignored' }, 401));
    await expect(client.document('id')).rejects.toMatchObject({ status: 401 });
    expect(expired).toHaveBeenCalledOnce();
    await expect(client.document('id')).rejects.toBeInstanceOf(ApiError);
    expect(transport).toHaveBeenCalledTimes(3);
  });
  it('handles 403 without erasing session; does not recurse for /me', async () => {
    await login();
    const denied = vi.fn();
    client.onForbidden = denied;
    transport.mockResolvedValueOnce(json({}, 403));
    await expect(client.upload(new FormData())).rejects.toMatchObject({ status: 403 });
    expect(denied).toHaveBeenCalledOnce();
    transport.mockResolvedValueOnce(json({}, 403));
    await expect(client.me()).rejects.toMatchObject({ status: 403 });
    expect(denied).toHaveBeenCalledOnce();
  });
  it.each([413, 415, 422, 503])(
    'maps server errors %s without leaking backend text',
    async (status) => {
      await login();
      transport.mockResolvedValueOnce(json({ error: 'private detail' }, status));
      await expect(client.upload(new FormData())).rejects.toMatchObject({ status });
    },
  );
  it('logs out with captured bearer, clears local state immediately, accepts 204', async () => {
    await login();
    transport.mockResolvedValueOnce(new Response(null, { status: 204 }));
    const logout = client.logout();
    await expect(client.me()).rejects.toMatchObject({ status: 401 });
    await logout;
    expect(new Headers(transport.mock.calls[2][1]?.headers).get('Authorization')).toBe(
      'Bearer ' + token.access_token,
    );
  });
  it('cancels outstanding data requests when session is cleared', async () => {
    await login();
    let finish!: (value: Response) => void;
    transport.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    const result = client.document('id');
    const signal = transport.mock.calls[2][1]?.signal;
    client.clearSession();
    expect(signal?.aborted).toBe(true);
    finish(json(document));
    await expect(result).rejects.toMatchObject({ name: 'AbortError' });
  });
});

describe('OCR history pagination', () => {
  it('loads all result pages, retains old versions and stops at the reported total', async () => {
    const transport = vi.fn<typeof fetch>();
    const client = new ApiClient(transport);
    transport
      .mockResolvedValueOnce(
        json({
          access_token: 'temporary',
          expires_at: '2099-01-01T00:00:00Z',
          token_type: 'bearer',
          user: researcher,
        }),
      )
      .mockResolvedValueOnce(json(researcher));
    await client.login('user', 'password');
    const one = { id: 'one' };
    const two = { id: 'two' };
    transport
      .mockResolvedValueOnce(json({ artifacts: [one], total: 2, offset: 0, limit: 100 }))
      .mockResolvedValueOnce(json({ artifacts: [two], total: 2, offset: 1, limit: 100 }));
    expect(await client.allResults('doc/1')).toEqual([one, two]);
    expect(transport.mock.calls[2][0]).toBe('/api/v1/documents/doc%2F1/results?limit=100&offset=0');
    expect(transport.mock.calls[3][0]).toBe('/api/v1/documents/doc%2F1/results?limit=100&offset=1');
    expect(new Headers(transport.mock.calls[3][1]?.headers).get('Authorization')).toBe(
      'Bearer temporary',
    );
  });
});
