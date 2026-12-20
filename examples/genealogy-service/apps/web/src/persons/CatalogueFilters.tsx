import { useState } from 'react';
import { Icon } from '../components/Icon';
import { catalogueParams, groups } from './catalogue';

export function CatalogueFilters({
  query,
  onSearch,
  onReset,
}: {
  query: URLSearchParams;
  onSearch: (query: URLSearchParams) => void;
  onReset: () => void;
}) {
  const [expanded, setExpanded] = useState(
    ['surname', 'document_id', 'confirmed'].some((key) => query.has(key)),
  );
  return (
    <form
      className="panel relation-filters person-filters"
      aria-label="Поиск и фильтры персон"
      onInput={(event) => {
        (event.currentTarget.elements.namedItem('period_to') as HTMLInputElement).setCustomValidity(
          '',
        );
      }}
      onSubmit={(event) => {
        event.preventDefault();
        const next = new URLSearchParams();
        for (const [name, value] of new FormData(event.currentTarget))
          if (typeof value === 'string' && value.trim()) next.set(name, value.trim());
        const from = Number(next.get('period_from')),
          to = Number(next.get('period_to'));
        const field = event.currentTarget.elements.namedItem('period_to') as HTMLInputElement;
        field.setCustomValidity(
          from && to && from > to ? 'Конец периода должен быть не раньше начала.' : '',
        );
        if (!event.currentTarget.checkValidity()) {
          setExpanded(true);
          event.currentTarget.reportValidity();
          return;
        }
        onSearch(catalogueParams(next));
      }}
    >
      <div className="person-name-search">
        <label htmlFor="person-query">Имя, фамилия или ФИО</label>
        <input
          id="person-query"
          name="q"
          type="search"
          maxLength={200}
          placeholder="Например, Иван Петров или Петров"
          defaultValue={query.get('q') || ''}
          aria-describedby="person-query-help"
        />
        <p id="person-query-help" className="muted">
          Можно ввести часть имени. Поиск также находит сведения и исходный текст упоминания.
        </p>
      </div>
      <div className="person-basic-filters">
        <label>
          Место рождения или проживания
          <input
            name="place"
            maxLength={200}
            placeholder="Например, Тула"
            defaultValue={query.get('place') || ''}
          />
        </label>
        <label>
          Период: с года
          <input
            name="period_from"
            type="number"
            min="1"
            max="9999"
            placeholder="1800"
            aria-describedby="person-period-help"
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
            placeholder="1900"
            aria-describedby="person-period-help"
            defaultValue={query.get('period_to') || ''}
          />
        </label>
      </div>
      <p className="muted" id="person-period-help">
        Учитываются известные даты рождения, смерти или документа, в том числе интервалы. Записи без
        дат не входят в выбранный период.
      </p>
      <details
        className="person-advanced"
        open={expanded}
        onToggle={(event) => setExpanded(event.currentTarget.open)}
      >
        <summary>
          Дополнительные параметры
          {['surname', 'document_id', 'confirmed'].some((key) => query.has(key))
            ? ' — применены'
            : ''}
        </summary>
        <div className="person-basic-filters">
          <label>
            Фамилия отдельно
            <input
              name="surname"
              maxLength={200}
              defaultValue={query.get('surname') || ''}
              aria-describedby="person-surname-help"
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
            Документ-источник (идентификатор)
            <input
              name="document_id"
              maxLength={200}
              defaultValue={query.get('document_id') || ''}
              aria-describedby="person-document-help"
            />
          </label>
        </div>
        <p className="muted" id="person-surname-help">
          Фильтр по фамилии работает, когда она выделена в документе отдельно. Для остальных записей
          используйте основной поиск.
        </p>
        <p className="muted" id="person-document-help">
          Необязательный фильтр для сохранённых ссылок. Сведения из одного документа также доступны
          в его карточке.
        </p>
      </details>
      <div className="person-filter-footer">
        <label>
          Группировка
          <select name="group_by" defaultValue={query.get('group_by') || 'surname'}>
            {Object.entries(groups).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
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
            onClick={onReset}
          >
            <Icon name="reset-filters" />
          </button>
        </div>
      </div>
    </form>
  );
}
