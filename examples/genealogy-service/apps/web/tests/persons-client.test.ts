import { expect, it, vi } from 'vitest';
import { ApiClient } from '../src/api/client';

it('reuses authenticated transport for catalogue, matching and saved candidates', async () => {
  const fetcher = vi
    .fn<typeof fetch>()
    .mockResolvedValueOnce(
      new Response(JSON.stringify({ access_token: 'test-only', expires_at: '2099-01-01' })),
    )
    .mockResolvedValueOnce(
      new Response(JSON.stringify({ id: 'u', role: 'researcher', login: 'test' })),
    )
    .mockImplementation(async () => new Response(JSON.stringify({ items: [], total: 0 })));
  const client = new ApiClient(fetcher);
  await client.login('test', 'test');
  await client.personCatalogue(
    new URLSearchParams({
      q: 'Петров',
      place: 'Тула',
      group_by: 'surname',
      offset: '20',
      limit: '20',
    }),
  );
  expect(String(fetcher.mock.calls.at(-1)?.[0])).toContain('/api/v1/mentions?');
  expect(new URL(String(fetcher.mock.calls.at(-1)?.[0]), 'http://test').searchParams.get('q')).toBe(
    'Петров',
  );
  await client.personMatches('mention/escaped', 20);
  expect(fetcher.mock.calls.at(-1)?.[0]).toBe(
    '/api/v1/mentions/mention%2Fescaped/matches?limit=20&offset=20',
  );
  await client.searchPersons({ name: 'Петров', min_score: 0, facts: [], offset: 0, limit: 20 });
  const [url, init] = fetcher.mock.calls.at(-1)!;
  expect(url).toBe('/api/v1/matches/search');
  expect(init?.method).toBe('POST');
  expect(new Headers(init?.headers).get('Authorization')).toBe('Bearer test-only');
  expect(JSON.parse(String(init?.body))).toEqual({
    name: 'Петров',
    min_score: 0,
    facts: [],
    offset: 0,
    limit: 20,
  });
});
