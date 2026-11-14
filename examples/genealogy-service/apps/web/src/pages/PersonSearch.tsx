import { useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { api } from '../api/client';
import { useAuth } from '../auth/AuthProvider';
import { ErrorBox } from '../components/common';
import { Comparison } from './PersonMatches';
import { Pagination, PersonResult } from '../persons/PersonResult';
import { useRequest } from '../persons/useRequest';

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
          <p role="status">
            Найдено: {data.total}. Проверено кандидатов: {data.checked_candidates}.
          </p>
          <p className={data.truncated ? 'warning' : 'muted'}>
            {data.truncated
              ? 'Выборка ограничена Backend: показаны результаты только среди отобранных кандидатов. Уточните запрос.'
              : 'Результаты в пределах отобранных Backend кандидатов.'}{' '}
            Запрос пользователя не является архивным свидетельством.
          </p>
          {!data.items.length && (
            <div className="panel relation-card">
              <h2>Совпадения не найдены</h2>
              <p>
                Измените ФИО или место рождения. Поиск использует только проиндексированные
                документы.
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
export function PersonSearch() {
  const { user } = useAuth();
  const [params, setParams] = useSearchParams();
  const name = params.get('name')?.trim().slice(0, 512) || '';
  const place = params.get('place')?.trim().slice(0, 512) || '';
  const raw = Number(params.get('offset'));
  const offset =
    Number.isSafeInteger(raw) && raw >= 0 && raw <= 180 ? Math.floor(raw / 20) * 20 : 0;
  const [notice, setNotice] = useState('');
  const [requestId, setRequestId] = useState(0);
  if (user?.role !== 'researcher')
    return (
      <>
        <h1>Генеалогический поиск</h1>
        <p>
          Запуск сопоставления доступен исследователю. Каталог и сохранённые совпадения доступны для
          просмотра.
        </p>
        <Link to="/persons">Каталог персон</Link>
      </>
    );
  return (
    <>
      <Link className="back-link" to="/persons">
        ← Каталог персон
      </Link>
      <h1>Генеалогический поиск</h1>
      <p>
        Сопоставление по существующему алгоритму Backend. Результаты не подтверждают тождество
        автоматически.
      </p>
      <form
        key={JSON.stringify([name, place])}
        className="panel relation-filters"
        onSubmit={(event) => {
          event.preventDefault();
          const form = new FormData(event.currentTarget);
          const nextName = String(form.get('name') || '').trim();
          if (!nextName) {
            setNotice('Введите ФИО для поиска.');
            return;
          }
          setNotice('');
          setRequestId((value) => value + 1);
          setParams({ name: nextName, place: String(form.get('place') || '').trim() });
        }}
      >
        <label>
          ФИО для сопоставления
          <input name="name" required maxLength={512} defaultValue={name} />
        </label>
        <label>
          Известное место рождения
          <input name="place" maxLength={512} defaultValue={place} />
        </label>
        <button className="primary" type="submit">
          Найти соответствия
        </button>
      </form>
      {notice && <p role="alert">{notice}</p>}
      {name ? (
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
        <p>Укажите известные сведения и запустите поиск.</p>
      )}
    </>
  );
}
