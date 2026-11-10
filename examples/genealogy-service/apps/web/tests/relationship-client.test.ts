import { expect, it, vi } from 'vitest';
import { ApiClient } from '../src/api/client';
import { json, researcher } from './fixtures';

it('keeps relationship credentials only in headers and sends exact optimistic concurrency fields', async () => {
  const transport = vi.fn<typeof fetch>();
  const client = new ApiClient(transport);
  transport
    .mockResolvedValueOnce(
      json({ access_token: 'private-test-token', expires_at: '2099-01-01', token_type: 'bearer' }),
    )
    .mockResolvedValueOnce(json(researcher));
  await client.login('researcher', 'test');
  transport.mockResolvedValueOnce(json({}));
  const body = {
    revision_id: 'rev-2',
    expected_decision_version: 3,
    request_id: 'request-1',
    action: 'reject' as const,
    reason: 'Source checked',
  };
  await client.decideRelation('edge/one', body);
  const [url, init] = transport.mock.calls[2];
  expect(url).toBe('/api/v1/relationships/edge%2Fone/decision');
  expect(new Headers(init?.headers).get('Authorization')).toBe('Bearer private-test-token');
  expect(JSON.parse(String(init?.body))).toEqual(body);
  transport.mockResolvedValueOnce(new Response(new Blob(['scan'])));
  await client.image('doc', 'page');
  transport.mockResolvedValueOnce(json({}));
  await client.result('doc', 'text-1');
  for (const [path, options] of transport.mock.calls.slice(2)) {
    expect(String(path)).not.toMatch(/token|bearer/i);
    expect(new Headers(options?.headers).get('Authorization')).toBe('Bearer private-test-token');
  }
});
it('refuses all relationship and source reads before authentication without issuing fetch', async () => {
  const transport = vi.fn<typeof fetch>();
  const client = new ApiClient(transport);
  await expect(client.relationships(new URLSearchParams())).rejects.toMatchObject({ status: 401 });
  await expect(client.relationship('r')).rejects.toMatchObject({ status: 401 });
  await expect(client.mentions()).rejects.toMatchObject({ status: 401 });
  await expect(client.result('doc', 'text')).rejects.toMatchObject({ status: 401 });
  await expect(client.image('doc', 'page')).rejects.toMatchObject({ status: 401 });
  expect(transport).not.toHaveBeenCalled();
});
