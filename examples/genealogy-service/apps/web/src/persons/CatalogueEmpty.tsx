import { Link } from 'react-router-dom';
import { api } from '../api/client';
import { ErrorBox } from '../components/common';
import { useRequest } from './useRequest';

export function CatalogueEmpty({
  filtered,
  offset,
  canUpload,
  reset,
  firstPage,
  refresh,
}: {
  filtered: boolean;
  offset: number;
  canUpload: boolean;
  reset: () => void;
  firstPage: () => void;
  refresh: () => void;
}) {
  if (offset > 0)
    return (
      <div className="panel relation-card">
        <h2>На этой странице записей нет</h2>
        <p>Список мог измениться. Вернитесь к началу результатов.</p>
        <button onClick={firstPage}>На первую страницу</button>
      </div>
    );
  if (filtered)
    return (
      <div className="panel relation-card">
        <h2>Персоны не найдены</h2>
        <p>
          По заданным параметрам ничего не найдено. Попробуйте часть имени, другое написание или
          уберите дополнительные фильтры.
        </p>
        <p>
          Упоминания появляются в каталоге после извлечения сведений из документов и добавления в
          поиск.
        </p>
        <div className="relation-actions">
          <button onClick={reset}>Сбросить условия поиска</button>
          <Link to="/persons/search">Искать с учётом вариантов имени</Link>
        </div>
      </div>
    );
  return <AvailableDocuments canUpload={canUpload} refresh={refresh} />;
}

function AvailableDocuments({ canUpload, refresh }: { canUpload: boolean; refresh: () => void }) {
  const { data, loading, error, retry } = useRequest('empty-catalogue-documents', (signal) =>
    api.documents('', 0, signal),
  );
  return (
    <div className="panel relation-card">
      <h2>В каталоге пока нет персон</h2>
      <p>
        Сведения о людях появляются после обработки документов, извлечения упоминаний и добавления
        их в поиск.
      </p>
      {loading && <p role="status">Проверяем наличие доступных документов…</p>}
      {error && (
        <>
          <p>Не удалось проверить документы. Причина отсутствия персон пока неизвестна.</p>
          <ErrorBox message={error} retry={retry} />
        </>
      )}
      {data &&
        (data.total === 0 ? (
          <p>Вам пока не доступны загруженные документы.</p>
        ) : (
          <>
            <p>
              Доступные документы: {data.total}. Упоминания из них пока не появились в каталоге.
            </p>
            <p>
              Откройте документы и проверьте обработку и извлечённые сведения. По данным каталога
              нельзя определить, завершена ли обработка или в документах не найдено людей.
            </p>
          </>
        ))}
      <div className="relation-actions">
        {canUpload && (
          <Link className="primary button" to="/documents/new">
            Загрузить документы
          </Link>
        )}
        <Link to="/documents">Открыть документы</Link>
        <button onClick={refresh}>Обновить каталог</button>
      </div>
      {!canUpload && <p className="muted">Загрузить и обработать документы может исследователь.</p>}
    </div>
  );
}
