import { expect, it, vi } from 'vitest';
import { ApiClient } from '../src/api/client';
import { json, researcher } from './fixtures';
it('uses the existing match endpoints with encoded IDs and exact decision fields', async () => {
  const fetcher = vi.fn<typeof fetch>();
  const client = new ApiClient(fetcher);
  fetcher
    .mockResolvedValueOnce(
      json({ access_token: 'test-only', expires_at: '2099-01-01', token_type: 'bearer' }),
    )
    .mockResolvedValueOnce(json(researcher));
  await client.login('researcher', 'test');
  fetcher.mockImplementation(async () => json({}));
  await client.matches('m/1', 20);
  await client.match('match/1');
  const body = { action: 'confirm' as const, revision_id: 'rev', reason: null };
  await client.decideMatch('match/1', body);
  expect(fetcher.mock.calls[2][0]).toBe('/api/v1/mentions/m%2F1/matches?limit=20&offset=20');
  expect(fetcher.mock.calls[3][0]).toBe('/api/v1/matches/match%2F1');
  expect(fetcher.mock.calls[4][0]).toBe('/api/v1/matches/match%2F1/decision');
  expect(JSON.parse(String(fetcher.mock.calls[4][1]?.body))).toEqual(body);
  for (const [, options] of fetcher.mock.calls.slice(2))
    expect(new Headers(options?.headers).get('Authorization')).toBe('Bearer test-only');
});
