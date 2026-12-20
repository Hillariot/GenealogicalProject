import { Link } from 'react-router-dom';
import { api } from '../api/client';
import { PersonPicker } from '../persons/PersonPicker';
import { useRequest } from '../persons/useRequest';
import { ErrorBox } from '../components/common';
import { relationTypes, relationStatuses } from './presentation';

function ParticipantFilter({ id, change }: { id: string; change: (id: string) => void }) {
  const { data, error, retry } = useRequest(id, (signal) =>
    id ? api.mention(id, signal) : Promise.resolve(null),
  );
  return (
    <>
      <PersonPicker
        id="relation-participant"
        title="Связи выбранного человека"
        value={data || null}
        onChange={(row) => change(row?.mention_id || '')}
      />
      {id && error && (
        <>
          <p>Не удалось загрузить выбранного участника. Ограничение поиска сохранено.</p>
          <ErrorBox message={error} retry={retry} />
          <button type="button" onClick={() => change('')}>
            Убрать ограничение по участнику
          </button>
        </>
      )}
    </>
  );
}
function DocumentScope({ id, clear }: { id: string; clear: () => void }) {
  const { data, error, retry } = useRequest(id, (signal) => api.document(id, signal));
  return (
    <div>
      <p>
        Поиск в документе:{' '}
        <Link to={'/documents/' + encodeURIComponent(id)}>
          {data?.title || 'Выбранный документ'}
        </Link>
      </p>
      {error && <ErrorBox message={error} retry={retry} />}
      <button type="button" className="text-button" onClick={clear}>
        Все документы
      </button>
    </div>
  );
}
export function RelationshipFilters({
  params,
  change,
  reset,
  threshold,
}: {
  params: URLSearchParams;
  change: (name: string, value: string) => void;
  reset: () => void;
  threshold?: number;
}) {
  const advancedActive =
    ['participant_id', 'source_id', 'period_from', 'period_to'].some((key) => !!params.get(key)) ||
    Number(params.get('min_confidence')) > 0 ||
    params.get('include_stale') === 'true' ||
    (!!params.get('sort') && params.get('sort') !== 'id');
  return (
    <section className="panel relation-filters relationship-filters" aria-label="Фильтры связей">
      <div className="relationship-basic-filters">
        <label>
          Имя участника или слова из источника
          <input
            type="search"
            value={params.get('q') || ''}
            maxLength={200}
            placeholder="Например, Петров или сын"
            onChange={(event) => change('q', event.target.value)}
          />
        </label>
        <label>
          Тип отношения
          <select
            value={params.get('type') || ''}
            onChange={(event) => change('type', event.target.value)}
          >
            <option value="">Все типы</option>
            {Object.entries(relationTypes).map(([key, title]) => (
              <option key={key} value={key}>
                {title}
              </option>
            ))}
          </select>
        </label>
        <label>
          Статус
          <select
            value={params.get('status') || (params.get('include_rejected') === 'true' ? 'all' : '')}
            onChange={(event) => change('status', event.target.value)}
          >
            <option value="">Действующие и предложенные</option>
            <option value="all">Все состояния</option>
            {Object.entries(relationStatuses).map(([key, title]) => (
              <option key={key} value={key}>
                {title}
              </option>
            ))}
          </select>
        </label>
      </div>
      <label className="checkbox-row">
        <input
          type="checkbox"
          checked={params.get('include_low_confidence') === 'true'}
          onChange={(event) => change('include_low_confidence', event.target.checked ? 'true' : '')}
        />
        Показать предположения
      </label>
      <p className="muted">
        Предположения с низкой оценкой{threshold != null ? ` ниже ${threshold}%` : ''} скрыты по
        умолчанию. Подтверждённые связи остаются видимыми. Проценты отражают оценку алгоритма, а не
        решение исследователя.
      </p>
      <details className="relationship-advanced" open={advancedActive || undefined}>
        <summary>Дополнительные параметры{advancedActive ? ' — применены' : ''}</summary>
        <ParticipantFilter
          id={params.get('participant_id') || ''}
          change={(id) => change('participant_id', id)}
        />
        <div className="relationship-basic-filters">
          <label>
            Оценка алгоритма от, %
            <input
              type="number"
              min="0"
              max="100"
              value={params.get('min_confidence') || ''}
              onChange={(event) => {
                if (event.target.validity.valid) change('min_confidence', event.target.value);
              }}
            />
          </label>
          <label>
            Год брака: с
            <input
              type="number"
              min="1"
              max="9999"
              value={params.get('period_from') || ''}
              onChange={(event) => {
                if (event.target.validity.valid) change('period_from', event.target.value);
              }}
            />
          </label>
          <label>
            Год брака: по
            <input
              type="number"
              min="1"
              max="9999"
              value={params.get('period_to') || ''}
              onChange={(event) => {
                if (event.target.validity.valid) change('period_to', event.target.value);
              }}
            />
          </label>
          <label>
            Сортировка
            <select
              value={params.get('sort') || 'id'}
              onChange={(event) => change('sort', event.target.value)}
            >
              <option value="id">Порядок каталога</option>
              <option value="confidence_desc">Сначала высокая оценка</option>
              <option value="confidence_asc">Сначала низкая оценка</option>
              <option value="newest">Сначала новые версии</option>
            </select>
          </label>
        </div>
        <p className="muted">
          Период учитывает дату брачного события. Связи без такой даты не входят в выбранный период.
          Фильтр оценки сохраняет подтверждённые и ручные связи.
        </p>
        <label className="checkbox-row">
          <input
            type="checkbox"
            checked={params.get('include_stale') === 'true'}
            onChange={(event) => change('include_stale', event.target.checked ? 'true' : '')}
          />
          Показать устаревшие предложения
        </label>
        {params.get('source_id') && (
          <p>
            Применено ограничение по источнику из сохранённой ссылки.{' '}
            <button type="button" className="text-button" onClick={() => change('source_id', '')}>
              Все источники
            </button>
          </p>
        )}
      </details>
      {params.get('document_id') && (
        <DocumentScope id={params.get('document_id')!} clear={() => change('document_id', '')} />
      )}
      <button type="button" onClick={reset}>
        Сбросить фильтры связей
      </button>
    </section>
  );
}
