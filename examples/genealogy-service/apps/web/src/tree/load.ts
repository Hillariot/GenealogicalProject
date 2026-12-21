import { api, ApiError } from '../api/client';
import type { MentionCard, GraphRelation as Relation } from '../api/types';

export type TreeSnapshot = {
  people?: MentionCard[];
  rows: Relation[];
  publicationThreshold: number;
};
function tooMany() {
  return new ApiError(
    422,
    'Слишком много связей для одной выборки. Выберите человека или ограничьте дерево документом.',
  );
}
// The snapshot includes all review states. Preserve paging checks on the legacy API.
async function loadCatalogue(
  documentId: string,
  signal: AbortSignal,
  participantId = '',
): Promise<TreeSnapshot> {
  const rows = new Map<string, Relation>();
  signal.throwIfAborted();
  const scope = new URLSearchParams();
  if (documentId) scope.set('document_id', documentId);
  if (participantId) scope.set('participant_id', participantId);
  try {
    const page = await api.graphRelationships(scope, signal);
    signal.throwIfAborted();
    if (
      page.offset !== 0 ||
      page.total !== page.items.length ||
      page.total > 1000 ||
      new Set(page.items.map((row) => row.id)).size !== page.total
    )
      throw new ApiError(409, 'Неполный ответ API. Обновите дерево или выберите документ.');
    return { rows: page.items, publicationThreshold: page.publication_threshold };
  } catch (error) {
    if (error instanceof ApiError && error.status === 422) throw tooMany();
    if (!(error instanceof ApiError) || error.status !== 404) throw error;
  }
  // Older deployments do not yet have the snapshot route.
  let total: number | undefined;
  let threshold: number | undefined;
  for (let offset = 0; offset <= 10000;) {
    signal.throwIfAborted();
    const query = new URLSearchParams({
      limit: '100',
      offset: String(offset),
      sort: 'id',
      include_low_confidence: 'true',
      include_stale: 'true',
      include_rejected: 'true',
    });
    scope.forEach((value, key) => query.set(key, value));
    const page = await api.relationships(query, signal).catch((error) => {
      if (error instanceof ApiError && error.status === 422) throw tooMany();
      throw error;
    });
    signal.throwIfAborted();
    if (
      (total !== undefined && total !== page.total) ||
      (threshold !== undefined && threshold !== page.publication_threshold)
    )
      throw new ApiError(409, 'Список связей изменился во время загрузки. Обновите дерево.');
    total = page.total;
    threshold = page.publication_threshold;
    if (
      page.offset !== offset ||
      offset + page.items.length > page.total ||
      page.total < 0 ||
      page.total > 1000 ||
      (!page.items.length && offset < page.total)
    )
      throw new ApiError(409, 'Неполный ответ API. Обновите дерево или выберите документ.');
    for (const row of page.items) {
      if (rows.has(row.id))
        throw new ApiError(409, 'Страницы связей пересекаются. Обновите дерево.');
      rows.set(row.id, row);
    }
    offset += page.items.length;
    if (offset >= page.total) return { rows: [...rows.values()], publicationThreshold: threshold };
  }
  throw new ApiError(422);
}

// Display scope only; never resolves identities or infers new relationships.
export function connectedRows(rows: Relation[], participant: string): Relation[] {
  if (!participant) return rows;
  const adjacency = new Map<string, Relation[]>();
  for (const row of rows)
    for (const id of new Set([row.source_endpoint, row.target_endpoint])) {
      const links = adjacency.get(id) || [];
      links.push(row);
      adjacency.set(id, links);
    }
  const pending = [participant],
    seen = new Set(pending),
    included = new Set<string>();
  for (let cursor = 0; cursor < pending.length; cursor++)
    for (const row of adjacency.get(pending[cursor]) || []) {
      included.add(row.id);
      for (const id of [row.source_endpoint, row.target_endpoint])
        if (id?.trim() && !seen.has(id)) {
          seen.add(id);
          pending.push(id);
        }
    }
  return rows.filter((row) => included.has(row.id));
}

export async function loadTreeSnapshot(
  documentId: string,
  signal: AbortSignal,
  participantId = '',
): Promise<TreeSnapshot> {
  try {
    const result = await loadCatalogue(documentId, signal);
    return { ...result, rows: connectedRows(result.rows, participantId) };
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 422 || !participantId) throw error;
  }
  return loadParticipants(documentId, signal, [participantId]);
}

async function loadParticipants(
  documentId: string,
  signal: AbortSignal,
  starts: string[],
): Promise<TreeSnapshot> {
  // Every participant query retains the same permissions, document and page checks.
  // retain all parallel hypotheses and marriages, with explicit errors instead of truncation.
  const pending = [...new Set(starts)],
    seen = new Set(pending),
    rows = new Map<string, Relation>();
  let threshold: number | undefined;
  for (let cursor = 0; cursor < pending.length;) {
    signal.throwIfAborted();
    const batch = pending.slice(cursor, cursor + 4);
    cursor += batch.length;
    const pages = await Promise.all(batch.map((id) => loadCatalogue(documentId, signal, id)));
    signal.throwIfAborted();
    for (const page of pages) {
      if (threshold !== undefined && threshold !== page.publicationThreshold)
        throw new ApiError(409, 'Настройки просмотра изменились. Обновите дерево.');
      threshold = page.publicationThreshold;
      for (const row of page.rows) {
        const previous = rows.get(row.id);
        if (
          previous &&
          (previous.revision_id !== row.revision_id ||
            previous.decision_version !== row.decision_version ||
            previous.status !== row.status ||
            previous.freshness !== row.freshness)
        )
          throw new ApiError(409, 'Связи изменились во время загрузки. Обновите дерево.');
        rows.set(row.id, row);
        if (rows.size > 10000)
          throw new ApiError(
            422,
            'В связанном дереве более 10000 связей. Ограничьте его документом.',
          );
        for (const id of [row.source_endpoint, row.target_endpoint])
          if (id?.trim() && !seen.has(id)) {
            seen.add(id);
            if (seen.size > 5000)
              throw new ApiError(
                422,
                'В связанном дереве более 5000 человек. Ограничьте его документом.',
              );
            pending.push(id);
          }
      }
    }
  }
  return { rows: [...rows.values()], publicationThreshold: threshold! };
}

export async function loadTree(
  documentId: string,
  signal: AbortSignal,
  participantId = '',
): Promise<Relation[]> {
  return (await loadTreeSnapshot(documentId, signal, participantId)).rows;
}

// The same scoped catalogue also includes occurrences without relationships.
export async function overviewSnapshot(
  documentId: string,
  signal: AbortSignal,
): Promise<TreeSnapshot> {
  const people = new Map<string, MentionCard>();
  let total: number | undefined;
  do {
    signal.throwIfAborted();
    const query = new URLSearchParams({ limit: '100', offset: String(people.size) });
    if (documentId) query.set('document_id', documentId);
    const page = await api.personCatalogue(query, signal);
    if (page.total > 5000)
      throw new ApiError(
        422,
        'В каталоге ' +
          page.total +
          ' записей. Для обзора доступно до 5000. Выберите документ или человека.',
      );
    if (
      (total !== undefined && total !== page.total) ||
      page.offset !== people.size ||
      people.size + page.items.length > page.total ||
      (!page.items.length && people.size < page.total)
    )
      throw new ApiError(409, 'Каталог изменился. Обновите дерево.');
    total = page.total;
    for (const person of page.items) {
      if (people.has(person.mention_id))
        throw new ApiError(409, 'Страницы каталога пересекаются. Обновите дерево.');
      people.set(person.mention_id, person);
    }
  } while (people.size < total);
  let snapshot: TreeSnapshot;
  try {
    snapshot = await loadCatalogue(documentId, signal);
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 422 || !people.size) throw error;
    snapshot = await loadParticipants(documentId, signal, [...people.keys()]);
  }
  return { ...snapshot, people: [...people.values()] };
}
