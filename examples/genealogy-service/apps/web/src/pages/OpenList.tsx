import { useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { api } from '../api/client';
import { parseOpenListLookup } from '../api/openlist';
import type {
  OpenListCard,
  OpenListQuery,
  OpenListRecordKey,
  OpenListRecordLookup,
} from '../api/openlist';
import { useAuth } from '../auth/AuthProvider';
import { ErrorBox } from '../components/common';
import { ExternalRecord, LocalRecord, OpenListRelevance } from '../components/OpenListRecord';
import { OpenListHistory, ReviewActions } from '../components/OpenListReview';
import { Pagination } from '../persons/PersonResult';
import { personName } from '../persons/catalogue';
import { useRequest } from '../persons/useRequest';
import type { MentionCard } from '../api/types';

function Candidates({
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
      {data && (
        <>
          {data.status === 'failed' && (
            <p role="alert">Поиск не завершился из-за ошибки источника.</p>
          )}
          {data.status === 'partial' && <p role="status">Поиск выполнен частично.</p>}
          {data.status === 'complete' && !data.items.length && (
            <p>В пределах поиска записи не найдены.</p>
          )}
          {(data.limitations.length > 0 || data.errors.length > 0) && (
            <details>
              <summary>Ограничения поиска и ошибки</summary>
              <ul>
                {data.limitations.map((message, index) => (
                  <li key={index}>{message}</li>
                ))}
                {data.errors.map(({ error: issue }, index) => (
                  <li key={index}>
                    {issue.upstream_code === 'search-text-disabled' ||
                    issue.upstream_code === 'search-title-disabled'
                      ? 'Стандартный поиск отключён источником. Используйте официальный расширенный поиск и откройте карточку по ссылке.'
                      : issue.code === 'rate_limited'
                        ? 'Источник ограничил частоту обращений.'
                        : issue.message}
                    {issue.retry_after_seconds != null &&
                      ' Повтор через ' + issue.retry_after_seconds + ' с.'}
                  </li>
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

function LocalChoices({ query, choose }: { query: string; choose: (id: string) => void }) {
  const [offset, setOffset] = useState(0);
  const { data, loading, error, retry } = useRequest(JSON.stringify([query, offset]), (signal) =>
    api.personCatalogue(
      new URLSearchParams({ q: query, limit: '20', offset: String(offset) }),
      signal,
    ),
  );
  return (
    <>
      {loading && <p role="status">Ищем локальные упоминания…</p>}
      {error && <ErrorBox message={error} retry={retry} />}
      {data?.items.length === 0 && <p>Упоминания не найдены.</p>}
      {data?.items.map((row) => (
        <p key={row.mention_id}>
          <button type="button" onClick={() => choose(row.mention_id)}>
            {personName(row)}
          </button>
          {' · '}
          {row.record.record.mention.original_text}
        </p>
      ))}
      {data && (offset > 0 || data.total > 20) && (
        <Pagination
          offset={offset}
          total={data.total}
          count={data.items.length}
          loading={loading}
          onPage={setOffset}
        />
      )}
    </>
  );
}

function CurrentRevision({
  card,
  inspect,
}: {
  card: OpenListCard;
  inspect: (key: OpenListRecordKey) => void;
}) {
  const [run, setRun] = useState(0);
  const current = useRequest(String(run), (signal) =>
    run ? api.openListCard({ page_id: card.record.source.page_id }, signal) : Promise.resolve(null),
  );
  const live = current.data?.record;
  const verified = live?.provenance_details?.mode === 'live';
  const matches =
    verified &&
    live.revision_id === card.record.revision_id &&
    live.content_sha256 === card.record.content_sha256;
  return (
    <div className="relation-card">
      <button type="button" onClick={() => setRun((value) => value + 1)}>
        Проверить текущую редакцию
      </button>
      {run > 0 && current.loading && <p role="status">Проверяем редакцию источника…</p>}
      {current.error && <ErrorBox message={current.error} retry={current.retry} />}
      {live && !verified && (
        <p className="warning">
          Актуальная редакция источника не подтверждена. Используется архивный снимок.
        </p>
      )}
      {matches && <p role="status">Текущая редакция и SHA-256 совпадают с архивной.</p>}
      {verified && !matches && (
        <>
          <p className="warning">Текущая редакция источника отличается ({live.revision_id}).</p>
          <button
            type="button"
            onClick={() => inspect({ page_id: live.source.page_id, revision_id: live.revision_id })}
          >
            Открыть текущую редакцию для сравнения
          </button>
        </>
      )}
    </div>
  );
}

function Comparison({
  local,
  reference,
  version,
  saved,
  inspect,
}: {
  local?: MentionCard;
  reference: OpenListRecordLookup;
  version: number;
  saved: () => void;
  inspect: (key: OpenListRecordKey) => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus(), []);
  const { data, loading, error, retry } = useRequest(JSON.stringify(reference), (signal) =>
    api.openListCard(reference, signal),
  );
  return (
    <section aria-label="Сравнение записей">
      <h2 ref={heading} tabIndex={-1}>
        Сравнение записей
      </h2>
      <div className="openlist-comparison">
        <article className="panel relation-card">
          <h3>Локальное упоминание</h3>
          {local ? <LocalRecord row={local} /> : <p>Выберите упоминание для сравнения.</p>}
        </article>
        <article className="panel relation-card">
          <h3>Историческая карточка</h3>
          {loading && <p role="status">Загружаем редакцию карточки…</p>}
          {error && <ErrorBox message={error} retry={retry} />}
          {data && <ExternalRecord card={data} />}
          {data?.record.provenance_details?.snapshot && (
            <CurrentRevision card={data} inspect={inspect} />
          )}
        </article>
      </div>
      {local && data?.classification === 'person' && (
        <ReviewActions
          key={local.mention_id + ':' + data.record.source.page_id + ':' + data.record.revision_id}
          local={local}
          source={{
            page_id: data.record.source.page_id,
            revision_id: data.record.revision_id,
            ...(data.record.provenance_details?.snapshot
              ? { snapshot_id: data.record.provenance_details.snapshot.snapshot_id }
              : {}),
          }}
          contentSha256={data.record.content_sha256}
          version={version}
          saved={saved}
        />
      )}
    </section>
  );
}

export function OpenListWorkspace() {
  const [params, setParams] = useSearchParams();
  const mention = params.get('mention')?.slice(0, 200) || '';
  const local = useRequest(mention, (signal) =>
    mention ? api.mention(mention, signal) : Promise.resolve(null),
  );
  const [query, setQuery] = useState<OpenListQuery>();
  const [run, setRun] = useState(0);
  const [choice, setChoice] = useState('');
  const [reference, setReference] = useState<OpenListRecordLookup>();
  const [lookupError, setLookupError] = useState('');
  const [recordRun, setRecordRun] = useState(0);
  const [version, setVersion] = useState(0);

  function choose(id: string) {
    setParams({ mention: id });
    setChoice('');
  }
  return (
    <>
      <Link className="back-link" to="/persons/search">
        ← Генеалогический поиск
      </Link>
      <h1>Открытый список</h1>
      <section className="panel relation-card">
        <h2>Открыть известную карточку</h2>
        <p>
          <a
            href="https://ru.openlist.wiki/Special:OlSearch?olsearch-advform=1"
            target="_blank"
            rel="noopener noreferrer"
          >
            Расширенный поиск на официальном сайте
          </a>
        </p>
        <form
          className="relation-filters"
          aria-label="Открыть карточку"
          onSubmit={(event) => {
            event.preventDefault();
            const values = new FormData(event.currentTarget);
            try {
              setReference(
                parseOpenListLookup(
                  String(values.get('record') || ''),
                  String(values.get('revision') || ''),
                ),
              );
              setLookupError('');
              setRecordRun((value) => value + 1);
            } catch (error) {
              setLookupError(error instanceof Error ? error.message : 'Некорректная ссылка.');
            }
          }}
        >
          <label>
            URL, название или page_id
            <input name="record" required maxLength={2048} />
          </label>
          <label>
            ID редакции (необязательно)
            <input name="revision" inputMode="numeric" maxLength={16} />
          </label>
          <button type="submit" className="primary">
            Загрузить карточку
          </button>
        </form>
        {lookupError && <p role="alert">{lookupError}</p>}
      </section>
      <form
        className="panel relation-filters"
        aria-label="Поиск в «Открытом списке»"
        onSubmit={(event) => {
          event.preventDefault();
          const values = new FormData(event.currentTarget);
          const text = String(values.get('name') || '').trim();
          const place = String(values.get('place') || '').trim();
          const characteristic = String(values.get('characteristic') || '').trim();
          if (!text) return;
          setQuery({
            criteria: { text, place: place || null, limit: 5 },
            ...(characteristic ? { characteristics: [{ text: characteristic }] } : {}),
          });
          setReference(undefined);
          setRun(run + 1);
        }}
      >
        <label>
          ФИО в «Открытом списке»
          <input name="name" required maxLength={200} />
        </label>
        <label>
          Известное место
          <input name="place" maxLength={200} />
        </label>
        <label>
          Историческая характеристика
          <input name="characteristic" maxLength={200} />
        </label>
        <button type="submit" className="primary">
          Найти в «Открытом списке»
        </button>
      </form>
      <section className="panel relation-card" aria-label="Выбор локального упоминания">
        <h2>Локальное упоминание</h2>
        {mention && local.loading && <p role="status">Загружаем упоминание…</p>}
        {local.error && <ErrorBox message={local.error} retry={local.retry} />}
        {local.data && <p>Выбрано: {personName(local.data)}</p>}
        <form
          className="relation-filters"
          onSubmit={(event) => {
            event.preventDefault();
            setChoice(String(new FormData(event.currentTarget).get('local') || '').trim());
          }}
        >
          <label>
            Имя в каталоге
            <input name="local" required maxLength={200} />
          </label>
          <button type="submit">Найти в каталоге</button>
        </form>
        {choice && <LocalChoices key={choice} query={choice} choose={choose} />}
      </section>
      {reference && (
        <Comparison
          key={JSON.stringify(reference) + ':' + recordRun}
          local={local.data ?? undefined}
          reference={reference}
          version={version}
          saved={() => setVersion((value) => value + 1)}
          inspect={setReference}
        />
      )}
      {query && <Candidates query={query} run={run} inspect={setReference} />}
      {mention && (
        <OpenListHistory
          key={mention + ':' + version}
          mention={mention}
          version={version}
          inspect={setReference}
        />
      )}
    </>
  );
}

export function OpenListPage() {
  const { user } = useAuth();
  return user?.role === 'researcher' ? (
    <OpenListWorkspace />
  ) : (
    <>
      <h1>Открытый список</h1>
      <p role="alert">Поиск и решения доступны исследователю.</p>
      <Link to="/persons">Вернуться в каталог персон</Link>
    </>
  );
}
