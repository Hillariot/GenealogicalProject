import { api, ApiError } from '../api/client';
import type { Relation } from '../api/types';

// The existing API caps each filtered catalogue at 1000 edges, 100 per page.
// Only existing read APIs; no automatic analysis/indexing or mutations.
async function loadCatalogue(
  documentId: string,
  signal: AbortSignal,
  participantId = '',
): Promise<Relation[]> {
  const rows = new Map<string, Relation>();
  let expectedTotal: number | undefined;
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
    if (documentId) query.set('document_id', documentId);
    if (participantId) query.set('participant_id', participantId);
    const page = await api.relationships(query, signal).catch((error) => {
      if (error instanceof ApiError && error.status === 422)
        throw new ApiError(
          422,
          'API ограничивает один каталог 1000 связями. Укажите ID участника для связанного графа или сузьте область документом.',
        );
      throw error;
    });
    signal.throwIfAborted();
    if (expectedTotal !== undefined && expectedTotal !== page.total)
      throw new ApiError(409, 'Список связей изменился во время загрузки. Обновите дерево.');
    expectedTotal = page.total;
    if (
      page.offset !== offset ||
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
    if (offset >= page.total) return [...rows.values()];
  }
  throw new ApiError(422);
}

export async function loadTree(
  documentId: string,
  signal: AbortSignal,
  participantId = '',
): Promise<Relation[]> {
  try {
    return await loadCatalogue(documentId, signal);
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 422 || !participantId) throw error;
  }
  // Existing participant filter bypasses the global catalogue cap. Read only; no inference.
  // Bounded batches, iterative traversal, all edges retained, including parallel hypotheses.
  const pending = [participantId];
  const seen = new Set(pending);
  const rows = new Map<string, Relation>();
  for (let cursor = 0; cursor < pending.length;) {
    signal.throwIfAborted();
    const batch = pending.slice(cursor, cursor + 4);
    cursor += batch.length;
    const pages = await Promise.all(batch.map((id) => loadCatalogue(documentId, signal, id)));
    signal.throwIfAborted();
    for (const page of pages)
      for (const row of page) {
        rows.set(row.id, row);
        if (rows.size > 10000)
          throw new ApiError(422, 'В связанном графе более 10000 связей. Уточните документ.');
        for (const id of [row.source_endpoint, row.target_endpoint])
          if (id?.trim() && !seen.has(id)) {
            seen.add(id);
            if (seen.size > 1000)
              throw new ApiError(
                422,
                'Связанный граф содержит более 1000 участников. Уточните документ.',
              );
            pending.push(id);
          }
      }
  }
  return [...rows.values()];
}
