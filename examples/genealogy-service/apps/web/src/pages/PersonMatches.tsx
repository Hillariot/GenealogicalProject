import { Link, useParams, useSearchParams } from 'react-router-dom';
import { api } from '../api/client';
import { ErrorBox } from '../components/common';
import type { MatchComparison } from '../api/persons';
import { explanationText } from '../persons/catalogue';
import { Pagination, PersonResult } from '../persons/PersonResult';
import { useRequest } from '../persons/useRequest';

export function Comparison({ value }: { value: MatchComparison }) {
  return (
    <>
      <p>
        Оценка алгоритма: {Number.isFinite(value.score) ? value.score : 'не указана'} из 100. Это не
        вероятность тождества.
      </p>
      <details>
        <summary>Основания и противоречия</summary>
        {value.explanations?.length ? (
          <ul>
            {value.explanations.map((item, index) => (
              <li key={index}>{explanationText(item)}</li>
            ))}
          </ul>
        ) : (
          <p>Основания не предоставлены.</p>
        )}
        {!!value.contradictions?.length && (
          <>
            <h4>Противоречия</h4>
            <ul>
              {value.contradictions.map((item, index) => (
                <li key={index}>{explanationText(item)}</li>
              ))}
            </ul>
          </>
        )}
        {!!value.insufficient?.length && (
          <>
            <h4>Недостаточно сведений</h4>
            <ul>
              {value.insufficient.map((item, index) => (
                <li key={index}>{explanationText(item)}</li>
              ))}
            </ul>
          </>
        )}
      </details>
    </>
  );
}
const statusLabels = {
  proposed: 'Предполагаемое соответствие',
  confirmed: 'Совпадение подтверждено исследователем',
  rejected: 'Совпадение отклонено',
};
export function PersonMatches() {
  const { id = '' } = useParams();
  const [params, setParams] = useSearchParams();
  const raw = Number(params.get('offset'));
  const offset =
    Number.isSafeInteger(raw) && raw >= 0 && raw <= 10000 ? Math.floor(raw / 20) * 20 : 0;
  const { data, error, loading, retry } = useRequest(id + ':' + offset, (signal) =>
    api.personMatches(id, offset, signal),
  );
  return (
    <>
      <Link className="back-link" to="/persons">
        ← Каталог персон
      </Link>
      <h1>Совпадения упоминания</h1>
      <p>Сохранённые результаты сопоставления. Решение по совпадению не объединяет записи.</p>
      <Link to={'/persons/' + encodeURIComponent(id)}>Карточка выбранной персоны</Link>
      {loading && <p role="status">Загружаем совпадения…</p>}
      {error && <ErrorBox message={error} retry={retry} />}
      {data && (
        <>
          {!data.items.length && (
            <section className="panel relation-card">
              <h2>Совпадений пока нет</h2>
              <p>Backend не предоставил сохранённых соответствий для этого упоминания.</p>
              {offset > 0 && <button onClick={() => setParams({})}>На первую страницу</button>}
            </section>
          )}
          {data.items.map((item) => (
            <article className="panel relation-card" key={item.id}>
              <strong>{statusLabels[item.status] || 'Статус не указан'}</strong>
              {!item.current && (
                <p className="warning">Результат устарел — исходные сведения изменились.</p>
              )}
              <PersonResult row={item.candidate} />
              <Comparison value={item.comparison} />
              <Link to={'/matches/' + encodeURIComponent(item.id)}>
                Сравнить и проверить совпадение
              </Link>
            </article>
          ))}
          <Pagination
            offset={offset}
            total={data.total}
            count={data.items.length}
            loading={loading}
            maximum={10000}
            onPage={(value) => setParams({ offset: String(value) })}
          />
        </>
      )}
    </>
  );
}
