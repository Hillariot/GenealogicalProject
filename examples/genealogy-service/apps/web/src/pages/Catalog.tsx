import { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { api, errorText, isAbort } from '../api/client';
import type { Document, DocumentList, Kind, Summary } from '../api/types';
import { useAuth } from '../auth/AuthProvider';
import { canEditDocument } from '../auth/documentAccess';
import { ArchiveLine, date, ErrorBox, kinds } from '../components/common';
import { Icon } from '../components/Icon';
import { Jobs } from '../components/Jobs';
import { DeleteDocumentDialog } from '../components/DeleteDocumentDialog';

function DocumentRow({
  document,
  onDelete,
}: {
  document: Summary;
  onDelete?: (document: Summary) => void;
}) {
  const [detail, setDetail] = useState<Document | null>(null);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setDetail(null);
    setError('');
    void api
      .document(document.id, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) setDetail(value);
      })
      .catch((error) => {
        if (!controller.signal.aborted && !isAbort(error)) setError(errorText(error));
      });
    return () => controller.abort();
  }, [document.id, retry]);
  return (
    <tr>
      <td data-label="Документ">
        <Link className="document-title" to={'/documents/' + encodeURIComponent(document.id)}>
          {document.title}
        </Link>
        <span className="document-type">{kinds[document.kind]}</span>
        <span className="badge neutral">
          {document.visibility === 'private' ? 'Приватный' : 'Общий'}
        </span>
      </td>
      <td className="archive-cell" data-label="Архивные реквизиты">
        {error ? (
          <ErrorBox message={error} retry={() => setRetry((value) => value + 1)} />
        ) : detail ? (
          <ArchiveLine archive={detail.archive_reference} />
        ) : (
          <span className="muted">Получаем реквизиты…</span>
        )}
      </td>
      <td className="date-cell" data-label="Дата загрузки">
        {date(document.created_at)}
      </td>
      <td data-label="Обработка">
        <Jobs documentId={document.id} compact />
      </td>
      <td data-label="Действия">
        <Link
          aria-label={'Просмотреть распознанный текст: ' + document.title}
          title="Просмотреть распознанный текст"
          className="document-overview"
          to={'/documents/' + encodeURIComponent(document.id) + '#ocr'}
        >
          Обзор
        </Link>
        {onDelete && (
          <button
            type="button"
            className="danger-button"
            aria-label={'Удалить: ' + document.title}
            onClick={() => onDelete(document)}
          >
            Удалить
          </button>
        )}
      </td>
    </tr>
  );
}
export function Catalog() {
  const { user } = useAuth();
  const [deleting, setDeleting] = useState<Summary | null>(null);
  const [notice, setNotice] = useState('');
  const [params, setParams] = useSearchParams();
  const rawKind = params.get('kind') || '';
  const kind: Kind | '' = Object.hasOwn(kinds, rawKind) ? (rawKind as Kind) : '';
  const rawLimit = Number(params.get('limit') || 10);
  const limit = rawLimit === 20 || rawLimit === 50 ? rawLimit : 10;
  const rawOffset = Number(params.get('offset') || 0);
  const offset =
    Number.isSafeInteger(rawOffset) && rawOffset >= 0
      ? Math.min(Math.floor(rawOffset / limit) * limit, 1000000)
      : 0;
  const [data, setData] = useState<DocumentList | null>(null);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setData(null);
    setError('');
    void api
      .documents(kind, offset, controller.signal, limit)
      .then((result) => {
        if (!controller.signal.aborted) setData(result);
      })
      .catch((error) => {
        if (!controller.signal.aborted && !isAbort(error)) setError(errorText(error));
      });
    return () => controller.abort();
  }, [kind, offset, limit, retry]);
  const change = (nextKind: string, nextOffset: number, nextLimit = limit) =>
    setParams({
      ...(nextKind ? { kind: nextKind } : {}),
      ...(nextOffset ? { offset: String(nextOffset) } : {}),
      ...(nextLimit !== 10 ? { limit: String(nextLimit) } : {}),
    });
  return (
    <>
      <header className="page-heading">
        <div>
          <p className="eyebrow">ВАШИ ПЕРВОИСТОЧНИКИ</p>
          <h1>Архив документов</h1>
          <p className="muted">Исторические записи, с которых начинается исследование.</p>
        </div>
        {user?.role === 'researcher' && (
          <Link className="primary" to="/documents/new">
            ＋ Загрузить документ
          </Link>
        )}
      </header>
      {notice && (
        <p role="status" className="notice">
          {notice}
        </p>
      )}
      <section className="panel">
        <div className="catalog-toolbar">
          <div>
            <h2>Все документы</h2>
            <p className="muted">Общие документы и ваши приватные материалы</p>
          </div>
          <label className="filter">
            Тип документа
            <select value={kind} onChange={(event) => change(event.target.value, 0)}>
              <option value="">Все типы</option>
              {Object.entries(kinds).map(([key, label]) => (
                <option key={key} value={key}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <button
            type="button"
            className="text-button"
            disabled={!params.size}
            onClick={() => setParams({})}
          >
            Сбросить фильтры
          </button>
        </div>
        {error ? (
          <ErrorBox message={error} retry={() => setRetry((value) => value + 1)} />
        ) : !data ? (
          <div className="empty" role="status">
            Загружаем документы…
          </div>
        ) : !data.items.length ? (
          <div className="empty">
            <div className="empty-icon">
              <Icon name="documents" />
            </div>
            <h3>
              {offset
                ? 'На этой странице документов нет'
                : kind
                  ? 'Документов этого типа пока нет'
                  : 'Начните с первого документа'}
            </h3>
            <p className="muted">
              {kind
                ? 'Выберите другой тип документа или сбросьте фильтры.'
                : offset
                  ? 'Вернитесь на первую страницу архива.'
                  : 'Загрузите фотографию, скан или PDF. Архивные реквизиты необязательны.'}
            </p>
            {kind && (
              <button type="button" onClick={() => setParams({})}>
                Показать все документы
              </button>
            )}
            {offset > 0 && <button onClick={() => change(kind, 0)}>На первую страницу</button>}
            {!offset && user?.role === 'researcher' && (
              <Link to="/documents/new" className="text-button">
                Загрузить скан →
              </Link>
            )}
          </div>
        ) : (
          <div className="table-scroll">
            <table className="catalog-table">
              <thead>
                <tr>
                  <th>Документ</th>
                  <th>Архивные реквизиты</th>
                  <th>Дата загрузки</th>
                  <th>Обработка</th>
                  <th>
                    <span className="sr-only">Открыть</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((document) => (
                  <DocumentRow
                    key={document.id}
                    document={document}
                    onDelete={canEditDocument(user, document) ? setDeleting : undefined}
                  />
                ))}
              </tbody>
            </table>
          </div>
        )}
        <footer className="pagination">
          <label className="page-size">
            Источников на странице
            <select
              value={limit}
              onChange={(event) => change(kind, 0, Number(event.target.value) as 10 | 20 | 50)}
            >
              <option value="10">10</option>
              <option value="20">20</option>
              <option value="50">50</option>
            </select>
          </label>
          <div>
            <button
              aria-label="Предыдущая страница"
              disabled={!offset || !data}
              onClick={() => change(kind, Math.max(0, offset - limit))}
            >
              ←
            </button>
            <span>Страница {offset / limit + 1}</span>
            <button
              aria-label="Следующая страница"
              disabled={
                !data ||
                !data.items.length ||
                offset + limit >= data.total ||
                offset + limit > 1000000
              }
              onClick={() => change(kind, offset + limit)}
            >
              →
            </button>
          </div>
        </footer>
      </section>
      {deleting && user?.role === 'researcher' && (
        <DeleteDocumentDialog
          document={deleting}
          onCancel={() => setDeleting(null)}
          onDeleted={(result) => {
            setDeleting(null);
            setNotice(
              result.cleanup_pending
                ? 'Документ удалён. Очистка файлов ожидает повторной попытки.'
                : 'Документ удалён.',
            );
            if (offset && data?.items.length === 1) change(kind, Math.max(0, offset - limit));
            else setRetry((value) => value + 1);
          }}
        />
      )}
      <p className="footnote">
        Завершение отдельного этапа не означает завершения генеалогического исследования.
      </p>
    </>
  );
}
