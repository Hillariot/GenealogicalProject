import { useRef, useState } from 'react';
import type { OpenListDecisionRequest, OpenListRecordKey } from '../api/openlist';
import type { MentionCard } from '../api/types';
import { api, ApiError, errorText } from '../api/client';
import { useRequest } from '../persons/useRequest';
import { ErrorBox } from './common';
import { OpenListSourceLink } from './OpenListRecord';
import { OpenListImportPanel } from './OpenListImport';

const statusLabels = {
  confirmed: 'Подтверждено',
  rejected: 'Отклонено',
  undecided: 'Без решения',
};
const actions = [
  ['confirmed', 'Подтвердить совпадение'],
  ['rejected', 'Отклонить совпадение'],
  ['undecided', 'Оставить без решения'],
] as const;

export function ReviewActions({
  local,
  source,
  contentSha256,
  version,
  saved,
}: {
  local: MentionCard;
  source: OpenListRecordKey;
  contentSha256: string;
  version: number;
  saved: () => void;
}) {
  const request = useRequest(
    JSON.stringify([local.mention_id, source.page_id, version]),
    (signal) => api.openListDecisions(local.mention_id, 0, source.page_id, signal),
  );
  const latest = request.data?.items[0];
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const lastRequest = useRef<{ body: string; id: string } | null>(null);

  async function decide(status: OpenListDecisionRequest['status']) {
    if (!local.record_id || !request.data || pending) return;
    const fields = {
      mention_id: local.mention_id,
      local_record_id: local.record_id,
      external_page_id: source.page_id,
      revision_id: source.revision_id,
      snapshot_id: source.snapshot_id ?? null,
      content_sha256: contentSha256,
      previous_id: latest?.id ?? null,
      status,
    };
    const body = JSON.stringify(fields);
    if (lastRequest.current?.body !== body) lastRequest.current = { body, id: crypto.randomUUID() };
    setPending(true);
    setError('');
    setNotice('');
    try {
      const row = await api.decideOpenList({ ...fields, request_id: lastRequest.current.id });
      setNotice(statusLabels[row.status]);
      saved();
    } catch (failure) {
      setError(errorText(failure));
      if (failure instanceof ApiError && failure.status === 409) request.retry();
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="panel relation-card">
      <h3>Решение исследователя</h3>
      {request.loading && <p role="status">Загружаем состояние решения…</p>}
      {request.error && <ErrorBox message={request.error} retry={request.retry} />}
      {latest && (
        <p>
          Последнее решение: {statusLabels[latest.status]} · редакция {latest.revision_id}
        </p>
      )}
      {(!local.current || !local.record_id) && (
        <p className="warning">Для решения требуется актуальная версия локального упоминания.</p>
      )}
      <div className="relation-actions">
        {actions.map(([status, label]) => (
          <button
            type="button"
            key={status}
            disabled={
              pending ||
              !request.data ||
              !local.current ||
              !local.record_id ||
              (latest?.status === status &&
                latest.revision_id === source.revision_id &&
                (latest.snapshot_id ?? undefined) === source.snapshot_id &&
                latest.local_record_id === local.record_id)
            }
            onClick={() => void decide(status)}
          >
            {label}
          </button>
        ))}
      </div>
      {error && <ErrorBox message={error} />}
      {notice && <p role="status">Решение сохранено. {notice}.</p>}
      {latest?.status === 'confirmed' &&
        latest.revision_id === source.revision_id &&
        (latest.snapshot_id ?? undefined) === source.snapshot_id &&
        latest.local_record_id === local.record_id &&
        local.current && <OpenListImportPanel key={latest.id} reviewId={latest.id} />}
    </div>
  );
}

export function OpenListHistory({
  mention,
  version,
  inspect,
}: {
  mention: string;
  version: number;
  inspect: (key: OpenListRecordKey) => void;
}) {
  const [offset, setOffset] = useState(0);
  const request = useRequest(JSON.stringify([mention, offset, version]), (signal) =>
    api.openListDecisions(mention, offset, undefined, signal),
  );
  return (
    <section className="panel relation-card" aria-label="История решений">
      <h2>История решений</h2>
      {request.loading && <p role="status">Загружаем историю…</p>}
      {request.error && <ErrorBox message={request.error} retry={request.retry} />}
      {request.data?.items.length === 0 && <p>Решений пока нет.</p>}
      {request.data?.items.map((row) => (
        <article className="relation-source" key={row.id}>
          <h3>
            <OpenListSourceLink url={row.source_url}>{row.source_title}</OpenListSourceLink>
          </h3>
          <p>
            {statusLabels[row.status]} · редакция {row.revision_id} · {row.reviewer_login} ·{' '}
            <time dateTime={row.created_at}>
              {new Date(row.created_at).toLocaleString('ru-RU')}
            </time>
          </p>
          <button
            type="button"
            onClick={() =>
              inspect({
                page_id: row.external_page_id,
                revision_id: row.revision_id,
                ...(row.snapshot_id ? { snapshot_id: row.snapshot_id } : {}),
              })
            }
          >
            Открыть для пересмотра
          </button>
        </article>
      ))}
      {(offset > 0 || request.data?.has_more) && (
        <nav className="pagination" aria-label="Страницы истории">
          <button type="button" disabled={offset === 0} onClick={() => setOffset(offset - 20)}>
            Назад
          </button>
          <button
            type="button"
            disabled={!request.data?.has_more}
            onClick={() => setOffset(offset + 20)}
          >
            Далее
          </button>
        </nav>
      )}
    </section>
  );
}
