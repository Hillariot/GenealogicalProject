import { Link } from 'react-router-dom';
import { api } from '../api/client';
import { useRequest } from './useRequest';
import { ArchiveLine } from '../components/common';
import type { MentionCard } from '../api/types';
import { basicInfo, factValues, personName, personPath, treePath } from './catalogue';

export function PersonLinks({ row }: { row: MentionCard }) {
  return (
    <div className="relation-actions person-links">
      <Link to={personPath(row)}>Карточка персоны</Link>
      <Link to={treePath(row)}>Генеалогическое дерево</Link>
      <Link to={'/persons/' + encodeURIComponent(row.mention_id) + '/matches'}>Совпадения</Link>
      <Link to={'/relationships?' + new URLSearchParams({ participant_id: row.mention_id })}>
        Родственные связи
      </Link>
    </div>
  );
}
export function PersonResult({ row }: { row: MentionCard }) {
  const source = useRequest(row.document_id, (signal) => api.document(row.document_id, signal));
  const page = source.data?.pages?.find((page) => page.id === row.page_id);
  const conflicting = row.record.record.facts.some(
    (fact) => Array.isArray(fact.contradicts_ids) && fact.contradicts_ids.length > 0,
  );
  const sourcePath =
    '/documents/' +
    encodeURIComponent(row.document_id) +
    (row.page_id ? '?' + new URLSearchParams({ page_id: row.page_id }) : '');
  const facts = [
    ['Рождение:', factValues(row, ['birth_date']) || 'дата не указана'],
    ['Место рождения', factValues(row, ['birth_place']) || 'не указано'],
    ['Смерть:', factValues(row, ['death_date']) || 'дата не указана'],
    ['Место смерти', factValues(row, ['death_place']) || 'не указано'],
    [
      'Место проживания',
      factValues(row, ['residence', 'residence_place', 'location']) || 'не указано',
    ],
  ];
  return (
    <div className="person-result">
      <div className="person-record-states">
        <span className={'badge ' + (row.person_id ? 'completed' : 'neutral')}>
          {row.person_id ? 'Упоминание установленной личности' : 'Упоминание в источнике'}
        </span>
        {!row.current && (
          <span className="badge queued">Исходные сведения устарели — требуется проверка</span>
        )}
        {conflicting && <span className="badge failed">Есть противоречивые сведения</span>}
      </div>
      <h3>
        <Link to={personPath(row)}>{personName(row)}</Link>
      </h3>
      <dl className="person-facts">
        {facts.map(([label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      <p>{factValues(row, ['description', 'biography']) || basicInfo(row)}</p>
      {row.record.record.mention.original_text && (
        <details className="person-quote">
          <summary>Фрагмент упоминания в документе</summary>
          <blockquote className="preserve">{row.record.record.mention.original_text}</blockquote>
        </details>
      )}
      <div className="relation-source">
        <p className="person-source-title">
          Источник:{' '}
          {source.data ? (
            <Link to={'/documents/' + encodeURIComponent(row.document_id)}>
              {source.data.title || 'Документ без названия'}
            </Link>
          ) : source.error ? (
            <>
              Название документа недоступно.{' '}
              <button type="button" className="text-button" onClick={source.retry}>
                Повторить загрузку названия
              </button>
            </>
          ) : (
            'Загружаем название документа…'
          )}
        </p>
        {source.data && (
          <p>
            <ArchiveLine archive={source.data.archive_reference ?? null} />
            {page && (
              <>
                {' '}
                · Страница {page.page_number}
                {page.archive_sheet && <> · лист {page.archive_sheet}</>}
              </>
            )}
          </p>
        )}
        <Link to={sourcePath}>Открыть документ-источник</Link>
      </div>
      <PersonLinks row={row} />
    </div>
  );
}
export function Pagination({
  offset,
  total,
  count,
  loading,
  onPage,
  maximum = 10000000,
}: {
  offset: number;
  total: number;
  count: number;
  loading: boolean;
  onPage: (offset: number) => void;
  maximum?: number;
}) {
  return (
    <nav className="pagination" aria-label="Страницы результатов">
      <button disabled={loading || offset === 0} onClick={() => onPage(Math.max(0, offset - 20))}>
        Предыдущая страница
      </button>
      <span aria-live="polite">
        {count
          ? `${offset + 1}–${offset + count} из ${total}`
          : total
            ? `На странице нет записей (всего ${total})`
            : '0 записей'}
      </span>
      <button
        disabled={loading || !count || offset + 20 >= total || offset + 20 > maximum}
        onClick={() => onPage(offset + 20)}
      >
        Следующая страница
      </button>
    </nav>
  );
}
