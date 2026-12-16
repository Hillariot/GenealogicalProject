import { api } from '../api/client';
import type { CataloguePerson } from '../api/persons';
import { PersonResult } from './PersonResult';
import { useRequest } from './useRequest';

export function CatalogueCard({ row }: { row: CataloguePerson }) {
  const matches = useRequest(row.mention_id, (signal) =>
    api.personMatches(row.mention_id, 0, signal),
  );
  const proposed = matches.data?.items.some((item) => item.current && item.status === 'proposed');
  const confirmed = matches.data?.items.some((item) => item.current && item.status === 'confirmed');
  const contradictions = matches.data?.items.some(
    (item) =>
      item.current && item.status !== 'rejected' && !!item.comparison.contradictions?.length,
  );
  return (
    <article className="panel relation-card person-card">
      <PersonResult row={row} />
      <div className="person-record-states">
        {proposed && <span className="badge queued">Возможное совпадение — нужна проверка</span>}
        {confirmed && <span className="badge completed">Есть подтверждённое совпадение</span>}
        {contradictions && <span className="badge failed">В совпадениях есть противоречия</span>}
      </div>
      {confirmed && (
        <p className="muted">Подтверждение совпадения само по себе не объединяет записи.</p>
      )}
      {matches.loading && <p className="muted">Проверяем сохранённые совпадения…</p>}
      {matches.error && (
        <p className="warning">
          Сведения о совпадениях недоступны.{' '}
          <button className="text-button" onClick={matches.retry}>
            Повторить загрузку совпадений
          </button>
        </p>
      )}
      {!!matches.data && matches.data.total > matches.data.items.length && (
        <p className="muted">
          Показаны состояния первых {matches.data.items.length} совпадений. Все результаты доступны
          по ссылке «Совпадения».
        </p>
      )}
      <p className="muted">
        {row.catalogue?.has_confirmed_relations
          ? 'Есть подтверждённые исследователем связи'
          : 'Подтверждённые связи не зарегистрированы'}
      </p>
    </article>
  );
}
