import { Fragment } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { api } from '../api/client';
import { Icon } from '../components/Icon';
import { ErrorBox } from '../components/common';
import { catalogueParams, groups } from '../persons/catalogue';
import { Pagination, PersonResult } from '../persons/PersonResult';
import { useRequest } from '../persons/useRequest';

export function Persons() {
  const [params, setParams] = useSearchParams();
  const query = catalogueParams(params);
  const key = query.toString();
  const offset = Number(query.get('offset'));
  const { data, error, loading, retry } = useRequest(key, (signal) =>
    api.personCatalogue(new URLSearchParams(key), signal),
  );
  const grouped = query.get('group_by') !== 'none';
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
            Отдельные упоминания людей в документах. Совпадения требуют проверки исследователем.
          </p>
        </div>
        <Link className="primary button person-search-link" to="/persons/search">
          <span>Генеалогический поиск</span>
        </Link>
      </header>
      <form
        key={key}
        onInput={(event) => {
          const field = event.currentTarget.elements.namedItem('period_to') as HTMLInputElement;
          field.setCustomValidity('');
        }}
        className="panel relation-filters person-filters"
        aria-label="Поиск и фильтры персон"
        onSubmit={(event) => {
          event.preventDefault();
          const form = new FormData(event.currentTarget);
          const next = new URLSearchParams();
          for (const [name, value] of form)
            if (typeof value === 'string' && value.trim()) next.set(name, value.trim());
          const from = Number(next.get('period_from')),
            to = Number(next.get('period_to'));
          const field = event.currentTarget.elements.namedItem('period_to') as HTMLInputElement;
          field.setCustomValidity(
            from && to && from > to ? 'Конец периода должен быть не раньше начала.' : '',
          );
          if (!event.currentTarget.reportValidity()) return;
          setParams(catalogueParams(next));
        }}
      >
        <label>
          Поиск по ФИО, сведениям или ID
          <input name="q" maxLength={200} defaultValue={query.get('q') || ''} type="search" />
        </label>
        <label>
          Фамилия (если выделена в источнике)
          <input name="surname" maxLength={200} defaultValue={query.get('surname') || ''} />
        </label>
        <label>
          Место рождения или проживания
          <input name="place" maxLength={200} defaultValue={query.get('place') || ''} />
        </label>
        <label>
          Период: с года
          <input
            name="period_from"
            type="number"
            min="1"
            max="9999"
            defaultValue={query.get('period_from') || ''}
          />
        </label>
        <label>
          Период: по год
          <input
            name="period_to"
            type="number"
            min="1"
            max="9999"
            defaultValue={query.get('period_to') || ''}
            onChange={(event) => event.target.setCustomValidity('')}
          />
        </label>
        <label>
          Подтверждённые связи
          <select name="confirmed" defaultValue={query.get('confirmed') || ''}>
            <option value="">Все записи</option>
            <option value="true">Есть подтверждённые</option>
            <option value="false">Нет подтверждённых</option>
          </select>
        </label>
        <label>
          Группировка
          <select name="group_by" defaultValue={query.get('group_by') || 'none'}>
            {Object.entries(groups).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <label>
          ID документа
          <input name="document_id" maxLength={200} defaultValue={query.get('document_id') || ''} />
        </label>
        <div className="relation-actions person-filter-actions">
          <button className="primary" type="submit">
            Найти
          </button>
          <button
            type="button"
            className="icon-button"
            aria-label="Сбросить фильтры"
            title="Сбросить фильтры"
            onClick={() => setParams({})}
          >
            <Icon name="reset-filters" />
          </button>
        </div>
        <p className="muted">
          Период проверяет известные даты рождения, смерти или документа, включая интервалы. Записи
          без дат не входят в выбранный период. Группы могут продолжаться на следующей странице.
        </p>
      </form>
      {error && <ErrorBox message={error} retry={retry} />}
      {loading && <p role="status">Загружаем каталог персон…</p>}
      {data && (
        <section aria-label="Результаты каталога" aria-busy={loading}>
          <p role="status">Найдено записей: {data.total}</p>
          {!data.items.length && (
            <div className="panel relation-card">
              <h2>{offset ? 'На этой странице записей нет' : 'Персоны не найдены'}</h2>
              <p>
                Измените условия или сбросьте фильтры. Упоминания появляются после извлечения и
                индексации документов.
              </p>
              {offset > 0 && <button onClick={() => page(0)}>На первую страницу</button>}
            </div>
          )}
          {data.items.map((row, index) => (
            <Fragment key={row.mention_id}>
              {grouped &&
                (index === 0 ||
                  row.catalogue?.group !== data.items[index - 1].catalogue?.group) && (
                  <h2 className="person-group">
                    {row.catalogue?.group == null || row.catalogue.group === ''
                      ? 'Сведения для группировки не указаны'
                      : query.get('group_by') === 'period'
                        ? `${row.catalogue.group}–${Number(row.catalogue.group) + 99}`
                        : row.catalogue.group}
                  </h2>
                )}
              <article className="panel relation-card">
                <PersonResult row={row} />
                <p>
                  {row.catalogue?.has_confirmed_relations
                    ? 'Есть подтверждённые исследователем связи'
                    : 'Подтверждённые связи не зарегистрированы'}
                </p>
              </article>
            </Fragment>
          ))}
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
