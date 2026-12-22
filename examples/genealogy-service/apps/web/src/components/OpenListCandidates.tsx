import { Link } from 'react-router-dom';
import { api } from '../api/client';
import type { OpenListQuery, OpenListRecordKey } from '../api/openlist';
import {
  officialOpenListSearch,
  openListError,
  openListLimitation,
  searchDisabled,
} from '../api/openlistMessages';
import { ErrorBox } from './common';
import { ExternalRecord, OpenListRelevance } from './OpenListRecord';
import { useRequest } from '../persons/useRequest';

export function Candidates({
  query,
  run,
  inspect,
}: {
  query: OpenListQuery;
  run: number;
  inspect: (key: OpenListRecordKey) => void;
}) {
  const { data, loading, error, retry } = useRequest(String(run), (signal) =>
    api.openListSearch(query, signal),
  );
  return (
    <section aria-label="Кандидаты из «Открытого списка»">
      {loading && <p role="status">Ищем записи…</p>}
      {error && <ErrorBox message={error} retry={retry} />}
      {(error || data?.errors.some(({ error: issue }) => searchDisabled(issue))) && (
        <p role="status">
          <a href={officialOpenListSearch} target="_blank" rel="noopener noreferrer">
            Перейти к поиску
          </a>
          {' · '}
          <Link
            to="/persons/openlist#openlist-card"
            onClick={() => document.getElementById('openlist-card')?.scrollIntoView()}
          >
            Открыть карточку по ссылке
          </Link>
        </p>
      )}
      {data && (
        <>
          {data.status === 'failed' && (
            <p role="alert">Поиск не завершился из-за ошибки источника.</p>
          )}
          {data.status === 'partial' && <p role="status">Поиск выполнен частично.</p>}
          {data.status === 'complete' && !data.items.length && (
            <p>В пределах поиска записи не найдены.</p>
          )}
          {data.errors.map(({ error: issue }, index) => (
            <p role="alert" key={index}>
              {openListError(issue)}
            </p>
          ))}
          {data.limitations.length > 0 && (
            <details>
              <summary>Ограничения поиска</summary>
              <ul>
                {data.limitations.map((message, index) => (
                  <li key={index}>{openListLimitation(message)}</li>
                ))}
              </ul>
            </details>
          )}
          {data.items.map((candidate) => {
            const record = candidate.extraction.record;
            return (
              <article className="panel relation-card" key={record.source.page_id}>
                <ExternalRecord card={candidate.extraction} brief />
                <OpenListRelevance candidate={candidate} />
                <button
                  type="button"
                  onClick={() =>
                    inspect({
                      page_id: record.source.page_id,
                      revision_id: record.revision_id,
                      ...(record.provenance_details?.snapshot
                        ? { snapshot_id: record.provenance_details.snapshot.snapshot_id }
                        : {}),
                    })
                  }
                >
                  Открыть карточку
                </button>
              </article>
            );
          })}
        </>
      )}
    </section>
  );
}
