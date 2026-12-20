import { api } from '../api/client';
import { ErrorBox } from '../components/common';
import { useRequest } from '../persons/useRequest';

export function RelationshipEmpty({
  filtered,
  offset,
  reset,
  firstPage,
  showHidden,
  add,
}: {
  filtered: boolean;
  offset: number;
  reset: () => void;
  firstPage: () => void;
  showHidden: () => void;
  add?: () => void;
}) {
  if (offset > 0)
    return (
      <div className="panel relation-card">
        <h2>На этой странице связей нет</h2>
        <button onClick={firstPage}>На первую страницу</button>
      </div>
    );
  if (filtered)
    return (
      <div className="panel relation-card">
        <h2>Связи не найдены</h2>
        <p>
          Измените имя, тип отношения или другие условия. Слабые предположения могут быть скрыты
          настройками просмотра.
        </p>
        <button onClick={reset}>Сбросить условия поиска связей</button>
      </div>
    );
  return <EmptyOverview showHidden={showHidden} add={add} />;
}
function EmptyOverview({ showHidden, add }: { showHidden: () => void; add?: () => void }) {
  const { data, loading, error, retry } = useRequest('all-relationship-count', (signal) =>
    api.relationships(
      new URLSearchParams({
        limit: '1',
        offset: '0',
        include_low_confidence: 'true',
        include_stale: 'true',
        include_rejected: 'true',
      }),
      signal,
    ),
  );
  return (
    <div className="panel relation-card">
      <h2>
        {data
          ? data.total
            ? 'Связи скрыты настройками просмотра'
            : 'Родственных связей пока нет'
          : 'Нет связей для отображения'}
      </h2>
      {loading && <p role="status">Проверяем наличие скрытых связей…</p>}
      {error && (
        <>
          <p>Не удалось проверить скрытые связи. Нельзя утверждать, что в базе их нет.</p>
          <ErrorBox message={error} retry={retry} />
        </>
      )}
      <p>
        Предполагаемые связи появляются после обработки документов и анализа извлечённых сведений.
        Исследователь проверяет источники и подтверждает или отклоняет предложения.
      </p>
      {data && data.total > 0 && <button onClick={showHidden}>Показать все доступные связи</button>}
      {add && (
        <button type="button" className="primary" onClick={add}>
          Добавить связь вручную
        </button>
      )}
    </div>
  );
}
