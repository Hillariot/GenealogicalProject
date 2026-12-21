import { beforeEach, afterEach, expect, it, vi } from 'vitest';
import { api, ApiError } from '../src/api/client';
import { loadTree } from '../src/tree/load';
import { relation } from './tree-fixtures';
beforeEach(() => {
  vi.spyOn(api, 'graphRelationships').mockRejectedValue(new ApiError(404));
});
afterEach(() => vi.restoreAllMocks());
const signal = () => new AbortController().signal;
it('loads all real API pages with weak and stale hypotheses and exact document filtering', async () => {
  const spy = vi.spyOn(api, 'relationships').mockImplementation(async (query) => {
    const offset = Number(query.get('offset'));
    return {
      items: Array.from({ length: offset ? 1 : 100 }, (_, i) => relation('r' + (offset + i))),
      limit: 100,
      offset,
      total: 101,
      publication_threshold: 35,
    };
  });
  expect(await loadTree('doc / one', signal())).toHaveLength(101);
  expect(spy).toHaveBeenCalledTimes(2);
  for (const [query] of spy.mock.calls) {
    expect(query.get('document_id')).toBe('doc / one');
    expect(query.get('include_low_confidence')).toBe('true');
    expect(query.get('include_stale')).toBe('true');
    expect(query.get('include_rejected')).toBe('true');
  }
});
it('fails explicitly on a partial or overlapping catalogue and propagates API limits', async () => {
  const spy = vi
    .spyOn(api, 'relationships')
    .mockResolvedValue({ items: [], offset: 0, limit: 100, total: 1, publication_threshold: 35 });
  await expect(loadTree('', signal())).rejects.toMatchObject({ status: 409 });
  spy
    .mockResolvedValueOnce({
      items: [relation()],
      offset: 0,
      limit: 1,
      total: 2,
      publication_threshold: 35,
    })
    .mockResolvedValueOnce({
      items: [relation()],
      offset: 1,
      limit: 1,
      total: 2,
      publication_threshold: 35,
    });
  await expect(loadTree('', signal())).rejects.toMatchObject({ status: 409 });
  spy.mockRejectedValueOnce(new ApiError(422));
  await expect(loadTree('', signal())).rejects.toMatchObject({ status: 422 });
});
it('rejects changed totals and cancels stale requests before reading another page', async () => {
  const spy = vi.spyOn(api, 'relationships');
  spy
    .mockResolvedValueOnce({
      items: [relation()],
      offset: 0,
      limit: 1,
      total: 2,
      publication_threshold: 35,
    })
    .mockResolvedValueOnce({ items: [], offset: 1, limit: 1, total: 0, publication_threshold: 35 });
  await expect(loadTree('', signal())).rejects.toMatchObject({ status: 409 });
  const controller = new AbortController();
  controller.abort();
  spy.mockClear();
  await expect(loadTree('', controller.signal)).rejects.toMatchObject({ name: 'AbortError' });
  expect(spy).not.toHaveBeenCalled();
});

it('loads 2000 edges among 1000 connected people through the existing participant filter when global catalogue is capped', async () => {
  const rows = Array.from({ length: 1000 }, (_, i) => [
    relation('parent' + i, 'm' + i, 'm' + ((i + 1) % 1000)),
    relation('spouse' + i, 'm' + i, 'm' + ((i + 2) % 1000), {
      type: 'spouse',
      direction: 'symmetric',
    }),
  ]).flat();
  const byPerson = new Map<string, typeof rows>();
  for (const row of rows)
    for (const id of [row.source_endpoint, row.target_endpoint]) {
      const list = byPerson.get(id) || [];
      list.push(row);
      byPerson.set(id, list);
    }
  const spy = vi.spyOn(api, 'relationships').mockImplementation(async (query) => {
    if (!query.has('participant_id')) throw new ApiError(422);
    const items = byPerson.get(query.get('participant_id')!) || [];
    return { items, total: items.length, offset: 0, limit: 100, publication_threshold: 35 };
  });
  const result = await loadTree('', signal(), 'm0');
  expect(result).toHaveLength(2000);
  expect(spy).toHaveBeenCalledTimes(1001);
  expect(new Set(result.flatMap((row) => [row.source_endpoint, row.target_endpoint])).size).toBe(
    1000,
  );
});

it('scopes a small global catalogue to the selected connected component without merging equal labels', async () => {
  const rows = [
    relation('a', 'm1', 'm2'),
    relation('b', 'm2', 'm3'),
    relation('other', 'same-name', 'other'),
  ];
  vi.spyOn(api, 'relationships').mockResolvedValue({
    items: rows,
    total: 3,
    limit: 100,
    offset: 0,
    publication_threshold: 35,
  });
  expect((await loadTree('', signal(), 'm1')).map((row) => row.id)).toEqual(['a', 'b']);
  expect(await loadTree('', signal(), 'isolated')).toEqual([]);
});
it('fails rather than silently mixing revisions during connected fallback', async () => {
  vi.spyOn(api, 'relationships').mockImplementation(async (query) => {
    if (!query.has('participant_id')) throw new ApiError(422);
    const row = relation();
    if (query.get('participant_id') === 'm2') row.revision_id = 'changed';
    return { items: [row], total: 1, limit: 100, offset: 0, publication_threshold: 35 };
  });
  await expect(loadTree('', signal(), 'm1')).rejects.toMatchObject({ status: 409 });
});

it('loads one scoped snapshot without a second catalogue request', async () => {
  const legacy = vi.spyOn(api, 'relationships');
  const rows = Array.from({ length: 999 }, (_, i) => relation('r' + i, 'm' + i, 'm' + (i + 1)));
  vi.mocked(api.graphRelationships).mockResolvedValue({
    items: rows,
    offset: 0,
    total: 999,
    limit: 1000,
    publication_threshold: 42,
  });
  expect(await loadTree('doc / one', signal(), 'm0')).toEqual(rows);
  expect(vi.mocked(api.graphRelationships).mock.calls[0][0].get('document_id')).toBe('doc / one');
  expect(api.graphRelationships).toHaveBeenCalledTimes(1);
  expect(legacy).not.toHaveBeenCalled();
});
it('does not retry forbidden or partial snapshots via another read path', async () => {
  const legacy = vi.spyOn(api, 'relationships');
  vi.mocked(api.graphRelationships)
    .mockRejectedValueOnce(new ApiError(403))
    .mockResolvedValueOnce({
      items: [relation()],
      offset: 0,
      total: 2,
      limit: 1000,
      publication_threshold: 35,
    });
  await expect(loadTree('doc', signal(), 'm1')).rejects.toMatchObject({ status: 403 });
  await expect(loadTree('doc', signal(), 'm1')).rejects.toMatchObject({ status: 409 });
  expect(legacy).not.toHaveBeenCalled();
});
