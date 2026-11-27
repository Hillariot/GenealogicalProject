import { Link } from 'react-router-dom';
import { api } from '../api/client';
import { useRequest } from './useRequest';
import type { MentionCard } from '../api/types';
import { basicInfo, factValues, personName, personPath, treePath } from './catalogue';

export function PersonLinks({ row }: { row: MentionCard }) {
  return (
    <div className="relation-actions">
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
  return (
    <>
      <h3>
        <Link to={personPath(row)}>{personName(row)}</Link>
      </h3>
      <p>
        Рождение: {factValues(row, ['birth_date']) || 'дата не указана'} · Смерть:{' '}
        {factValues(row, ['death_date']) || 'дата не указана'}
      </p>
      <p>
        Место:{' '}
        {factValues(row, ['birth_place', 'residence', 'residence_place', 'location']) ||
          'не указано'}
      </p>
      <p>{basicInfo(row)}</p>
      <p className={row.current ? 'muted' : 'warning'}>
        {row.current ? 'Упоминание в источнике' : 'Исходные сведения устарели — требуется проверка'}{' '}
        ·{' '}
        {source.data ? (
          <Link to={'/documents/' + encodeURIComponent(row.document_id)}>{source.data.title}</Link>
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
      <PersonLinks row={row} />
      <Link
        to={
          '/documents/' +
          encodeURIComponent(row.document_id) +
          '?' +
          new URLSearchParams({ page_id: row.page_id })
        }
      >
        Открыть документ-источник
      </Link>
    </>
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
        {total ? `${offset + 1}–${offset + count} из ${total}` : '0 записей'}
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
