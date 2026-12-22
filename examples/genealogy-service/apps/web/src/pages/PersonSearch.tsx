import { lazy, Suspense, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { api } from '../api/client';
import { ErrorBox } from '../components/common';
import { Comparison } from './PersonMatches';
import { Pagination, PersonResult } from '../persons/PersonResult';
import { useRequest } from '../persons/useRequest';
const Candidates = lazy(() =>
  import('../components/OpenListCandidates').then((module) => ({ default: module.Candidates })),
);
import type { OpenListQuery } from '../api/openlist';

function SearchResults({
  name,
  place,
  offset,
  requestId,
  page,
}: {
  name: string;
  place: string;
  offset: number;
  requestId: number;
  page: (value: number) => void;
}) {
  const key = JSON.stringify([name, place, offset, requestId]);
  const { data, error, loading, retry } = useRequest(key, (signal) =>
    api.searchPersons(
      {
        name,
        min_score: 0,
        offset,
        limit: 20,
        facts: place
          ? [{ predicate: 'birth_place', value: { value: place, precision: 'exact' } }]
          : [],
      },
      signal,
    ),
  );
  return (
    <>
      {loading && <p role="status">Выполняем генеалогический поиск…</p>}
      {error && <ErrorBox message={error} retry={retry} />}
      {data && (
        <section aria-label="Результаты генеалогического поиска">
          <h2>Мои документы</h2>
          <p>
            Результаты по запросу «{name}»{place && ` · ${place}`}
          </p>
          <p role="status">
            Найдено: {data.total}. Сопоставлено записей: {data.checked_candidates}.
          </p>
          <p className={data.truncated ? 'warning' : 'muted'}>
            {data.truncated
              ? 'Поиск охватил часть записей. Уточните имя или место рождения, чтобы сузить результаты.'
              : 'Показаны подходящие упоминания из обработанных документов.'}{' '}
            Совпадение имени само по себе не подтверждает, что это один человек.
          </p>
          {!data.items.length && (
            <div className="panel relation-card">
              <h2>Совпадения не найдены</h2>
              <p>
                Измените имя, фамилию или место рождения. Поиск использует сведения, уже добавленные
                в поиск из обработанных документов.
              </p>
              {offset > 0 && <button onClick={() => page(0)}>На первую страницу</button>}
            </div>
          )}
          {data.items.map((item) => (
            <article className="panel relation-card" key={item.candidate.mention_id}>
              <strong>Кандидат — тождество не установлено</strong>
              <PersonResult row={item.candidate} />
              <Comparison value={item.comparison} />
            </article>
          ))}
          <Pagination
            offset={offset}
            total={data.total}
            count={data.items.length}
            loading={loading}
            maximum={180}
            onPage={page}
          />
        </section>
      )}
    </>
  );
}
export function PersonSearch({ openList = false }: { openList?: boolean }) {
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const name = params.get('name')?.trim().slice(0, 512) || '';
  const place = params.get('place')?.trim().slice(0, 512) || '';
  const raw = Number(params.get('offset'));
  const offset =
    Number.isSafeInteger(raw) && raw >= 0 && raw <= 180 ? Math.floor(raw / 20) * 20 : 0;
  const [notice, setNotice] = useState('');
  const [requestId, setRequestId] = useState(0);
  type Mode = 'documents' | 'openlist' | 'all';
  const [mode, setMode] = useState<Mode>('documents');
  const [submittedMode, setSubmittedMode] = useState<Mode>('documents');
  const [external, setExternal] = useState<OpenListQuery>();
  return (
    <>
      <Link className="back-link" to="/persons">
        ← Каталог персон
      </Link>
      <h1>Генеалогический поиск</h1>
      {openList && <Link to="/persons/openlist">Поиск в «Открытом списке»</Link>}
      <p>
        Найдите возможные упоминания с учётом поддерживаемых вариантов написания имени и ошибок
        распознавания. Найденные записи проверяет исследователь.
      </p>
      <form
        key={JSON.stringify([name, place])}
        className="panel relation-filters person-matching-form"
        onSubmit={(event) => {
          event.preventDefault();
          const form = new FormData(event.currentTarget);
          const nextName = String(form.get('name') || '').trim();
          if (!nextName) {
            setNotice('Введите имя, фамилию или ФИО для поиска.');
            return;
          }
          setNotice('');
          const nextPlace = String(form.get('place') || '').trim();
          if (
            openList &&
            mode !== 'documents' &&
            (nextName.length > 200 || nextPlace.length > 200)
          ) {
            setNotice('Для внешнего поиска имя и место должны содержать не более 200 символов.');
            return;
          }
          setSubmittedMode(openList ? mode : 'documents');
          setExternal(
            openList && mode !== 'documents'
              ? {
                  criteria: { text: nextName, place: nextPlace || null, limit: 5 },
                }
              : undefined,
          );
          setRequestId((value) => value + 1);
          setParams({ name: nextName, place: nextPlace });
        }}
      >
        {openList && (
          <label>
            Источник поиска
            <select value={mode} onChange={(event) => setMode(event.target.value as Mode)}>
              <option value="documents">Мои документы</option>
              <option value="openlist">Открытый список</option>
              <option value="all">Все источники</option>
            </select>
          </label>
        )}
        {openList && mode !== 'documents' && (
          <p className="muted">
            После отправки формы введённые имя и место будут переданы внешнему источнику.
          </p>
        )}
        <label>
          Имя, фамилия или ФИО
          <input
            name="name"
            type="search"
            required
            maxLength={512}
            defaultValue={name}
            placeholder="Например, Иван Петров"
            aria-describedby="matching-name-help"
          />
        </label>
        <p id="matching-name-help" className="muted">
          Введите известную часть имени или полное имя, как оно встречается в источнике.
        </p>
        <details open={!!place} className="person-advanced">
          <summary>Дополнительные параметры</summary>
          <label>
            Известное место рождения
            <input name="place" maxLength={512} defaultValue={place} placeholder="Например, Тула" />
          </label>
        </details>
        <button className="primary" type="submit">
          Найти соответствия
        </button>
      </form>
      {notice && <p role="alert">{notice}</p>}
      {name && submittedMode !== 'openlist' ? (
        <SearchResults
          name={name}
          place={place}
          offset={offset}
          requestId={requestId}
          page={(value) => {
            const next = new URLSearchParams(params);
            next.set('offset', String(value));
            setParams(next);
          }}
        />
      ) : (
        !name && <p>Укажите известные сведения и запустите поиск.</p>
      )}
      {openList && external && (
        <>
          <h2>Открытый список</h2>
          <p>
            Результаты по запросу «{external.criteria.text}»
            {external.criteria.place && ` · ${external.criteria.place}`}
          </p>
          <Suspense fallback={<p role="status">Готовим внешний поиск…</p>}>
            <Candidates
              query={external}
              run={requestId}
              inspect={(key) => navigate('/persons/openlist', { state: { reference: key } })}
            />
          </Suspense>
        </>
      )}
    </>
  );
}
