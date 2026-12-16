import { useState, useEffect, useRef } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { api } from '../api/client';
import { ErrorBox } from '../components/common';
import { catalogueParams, catalogueGroups } from '../persons/catalogue';
import { CatalogueFilters } from '../persons/CatalogueFilters';
import { CatalogueEmpty } from '../persons/CatalogueEmpty';
import { CatalogueCard } from '../persons/CatalogueCard';
import { Pagination } from '../persons/PersonResult';
import { useRequest } from '../persons/useRequest';

export function Persons({ canUpload = false }: { canUpload?: boolean }) {
  const [params, setParams] = useSearchParams();
  const [resetId, setResetId] = useState(0);
  const query = catalogueParams(params);
  const key = query.toString();
  const offset = Number(query.get('offset'));
  const { data, error, loading, retry } = useRequest(key, (signal) =>
    api.personCatalogue(new URLSearchParams(key), signal),
  );
  const resultsHeading = useRef<HTMLHeadingElement>(null);
  const previousKey = useRef(key);
  useEffect(() => {
    if (data && previousKey.current !== key) {
      resultsHeading.current?.focus();
      previousKey.current = key;
    }
  }, [data, key]);
  function reset() {
    setResetId((value) => value + 1);
    setParams({});
  }
  const grouped = query.get('group_by') !== 'none';
  const filtered = [
    'q',
    'surname',
    'place',
    'document_id',
    'period_from',
    'period_to',
    'confirmed',
  ].some((key) => query.has(key));
  function page(value: number) {
    const next = new URLSearchParams(query);
    next.set('offset', String(value));
    setParams(next);
  }
  return (
    <>
      <header className="page-heading">
        <div>
          <p className="eyebrow">ЛЮДИ В ИСТОЧНИКАХ</p>
          <h1>Каталог персон</h1>
          <p>
            Найдите человека по имени и уточните поиск по месту или времени. Отдельные упоминания
            сохраняют связь с документами.
          </p>
        </div>
      </header>
      <CatalogueFilters
        key={key + ':' + resetId}
        query={query}
        onReset={reset}
        onSearch={(next) => {
          if (next.toString() === key) retry();
          else setParams(next);
        }}
      />
      <p className="person-search-help">
        Не уверены в написании имени? <Link to="/persons/search">Генеалогический поиск</Link>{' '}
        учитывает поддерживаемые варианты написания и известные сведения. Совпадения проверяет
        исследователь.
      </p>
      {error && <ErrorBox message={error} retry={retry} />}
      {loading && <p role="status">Загружаем каталог персон…</p>}
      {data && (
        <section aria-label="Результаты каталога" aria-busy={loading}>
          <h2 ref={resultsHeading} className="person-results-heading" tabIndex={-1}>
            Результаты поиска
          </h2>
          <p role="status">Найдено записей: {data.total}</p>
          {grouped && !!data.items.length && (
            <p className="muted">
              Группы можно свернуть. Количество указано для текущей страницы; группа может
              продолжаться на следующей.
            </p>
          )}
          {!data.items.length && (
            <CatalogueEmpty
              filtered={filtered}
              offset={offset}
              canUpload={canUpload}
              reset={reset}
              firstPage={() => page(0)}
              refresh={retry}
            />
          )}
          {grouped
            ? catalogueGroups(data.items, query.get('group_by') || '').map((group, index) => (
                <details
                  className="person-group panel"
                  key={group.key}
                  open={data.total <= 20 || index === 0}
                >
                  <summary>
                    <h2>{group.label}</h2>
                    <span>На странице: {group.items.length}</span>
                  </summary>
                  <div className="person-group-content">
                    {group.items.map((row) => (
                      <CatalogueCard key={row.mention_id} row={row} />
                    ))}
                  </div>
                </details>
              ))
            : data.items.map((row) => <CatalogueCard key={row.mention_id} row={row} />)}
          <Pagination
            offset={offset}
            total={data.total}
            count={data.items.length}
            loading={loading}
            onPage={page}
          />
        </section>
      )}
    </>
  );
}
