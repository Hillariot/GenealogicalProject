import { memo, useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { api, ApiError, errorText, isAbort } from '../api/client';
import type { DocumentList, Kind, Summary } from '../api/types';
import { useAuth } from '../auth/AuthProvider';
import { canEditDocument } from '../auth/documentAccess';
import { ArchiveLine, date, ErrorBox, kinds } from '../components/common';
import { Icon } from '../components/Icon';
import { CatalogueJobStatus } from '../components/Jobs';
import { POLL_MS } from '../hooks/useJobs';
import { DeleteDocumentDialog } from '../components/DeleteDocumentDialog';

const DocumentRow = memo(function DocumentRow({
  document,
  onDelete,
  pending,
  error,
}: {
  document: Summary;
  onDelete?: (document: Summary) => void;
  pending: boolean;
  error?: string;
}) {
  return (
    <tr data-document-id={document.id}>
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
        <ArchiveLine archive={document.archive_reference ?? null} />
      </td>
      <td className="date-cell" data-label="Дата загрузки">
        {date(document.created_at)}
      </td>
      <td data-label="Обработка">
        <CatalogueJobStatus job={document.latest_job} />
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
            disabled={pending}
            onClick={() => onDelete(document)}
          >
            {pending ? 'Удаляем…' : 'Удалить'}
          </button>
        )}
        {error && <ErrorBox message={error} />}
      </td>
    </tr>
  );
});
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
  const key = JSON.stringify([user?.id, user?.role, kind, offset, limit]);
  const [state, setState] = useState<{ key: string; data?: DocumentList; error?: string }>({
    key: '',
  });
  const current = state.key === key ? state : { key };
  const { data, error } = current;
  const [retry, setRetry] = useState(0);
  const request = useRef<AbortController | null>(null);
  const removals = useRef(new Map<string, AbortController>());
  const [pending, setPending] = useState<Record<string, boolean>>({});
  const [deleteErrors, setDeleteErrors] = useState<Record<string, string>>({});
  const currentPage = useRef({ key, data, kind, offset, limit });
  currentPage.current = { key, data, kind, offset, limit };
  useEffect(() => {
    const active = removals.current;
    return () => {
      for (const controller of active.values()) controller.abort();
      active.clear();
    };
  }, []);
  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    let failures = 0;
    let inFlight = false;
    const poll = async () => {
      if (inFlight || stopped) return;
      clearTimeout(timer);
      inFlight = true;
      const controller = new AbortController();
      request.current = controller;
      try {
        const result = await api.documents(kind, offset, controller.signal, limit);
        if (stopped || controller.signal.aborted) return;
        failures = 0;
        setState((previous) => {
          const known = new Map(
            (previous.key === key ? previous.data?.items : [])?.map((row) => [row.id, row]),
          );
          return {
            key,
            data: {
              ...result,
              items: result.items.map((row) => {
                const old = known.get(row.id);
                return old && JSON.stringify(old) === JSON.stringify(row) ? old : row;
              }),
            },
          };
        });
        if (
          result.items.some((row) => ['queued', 'running'].includes(row.latest_job?.status ?? ''))
        )
          timer = setTimeout(poll, POLL_MS);
      } catch (failure) {
        if (stopped || controller.signal.aborted || isAbort(failure)) return;
        const denied = failure instanceof ApiError && [401, 403, 404].includes(failure.status);
        setState((previous) => ({
          key,
          data: !denied && previous.key === key ? previous.data : undefined,
          error: errorText(failure),
        }));
        if (!denied && ++failures < 4)
          timer = setTimeout(poll, Math.min(POLL_MS * 2 ** failures, 30000));
      } finally {
        inFlight = false;
      }
    };
    void poll();
    window.addEventListener('focus', poll);
    return () => {
      stopped = true;
      request.current?.abort();
      clearTimeout(timer);
      window.removeEventListener('focus', poll);
    };
  }, [key, kind, offset, limit, retry]);
  const change = (nextKind: string, nextOffset: number, nextLimit = limit) =>
    setParams({
      ...(nextKind ? { kind: nextKind } : {}),
      ...(nextOffset ? { offset: String(nextOffset) } : {}),
      ...(nextLimit !== 10 ? { limit: String(nextLimit) } : {}),
    });
  async function remove(document: Summary) {
    if (removals.current.has(document.id)) return;
    const controller = new AbortController();
    removals.current.set(document.id, controller);
    setDeleting(null);
    setPending((previous) => ({ ...previous, [document.id]: true }));
    setDeleteErrors((previous) => ({ ...previous, [document.id]: '' }));
    try {
      const result = await api.deleteDocument(document.id, controller.signal);
      if (controller.signal.aborted) return;
      request.current?.abort();
      const visible = currentPage.current;
      const row = [
        ...window.document.querySelectorAll<HTMLTableRowElement>('tr[data-document-id]'),
      ].find((row) => row.dataset.documentId === document.id);
      const neighbour = row?.nextElementSibling ?? row?.previousElementSibling;
      const focus =
        !!row?.contains(window.document.activeElement) ||
        window.document.activeElement === window.document.body;
      const anchor =
        row && row.getBoundingClientRect().bottom < 0
          ? [...window.document.querySelectorAll<HTMLTableRowElement>('tr[data-document-id]')].find(
              (item) => item.getBoundingClientRect().bottom > 0,
            )
          : undefined;
      const top = anchor?.getBoundingClientRect().top;
      setState((previous) => {
        if (!previous.data?.items.some((item) => item.id === document.id)) return previous;
        return {
          ...previous,
          data: {
            ...previous.data,
            items: previous.data.items.filter((item) => item.id !== document.id),
            total: Math.max(0, previous.data.total - 1),
          },
        };
      });
      setNotice(
        result.cleanup_pending
          ? 'Документ удалён. Очистка файлов ожидает повторной попытки.'
          : 'Документ удалён.',
      );
      if (
        visible.offset &&
        visible.data?.items.length === 1 &&
        visible.data.items[0].id === document.id
      )
        change(visible.kind, Math.max(0, visible.offset - visible.limit), visible.limit);
      else setRetry((value) => value + 1);
      requestAnimationFrame(() => {
        if (anchor?.isConnected && top !== undefined)
          window.scrollBy(0, anchor.getBoundingClientRect().top - top);
        if (focus)
          (
            neighbour?.querySelector<HTMLElement>('.document-title') ??
            window.document.querySelector<HTMLElement>('.catalog-toolbar select')
          )?.focus({ preventScroll: true });
      });
    } catch (failure) {
      if (!controller.signal.aborted && !isAbort(failure))
        setDeleteErrors((previous) => ({
          ...previous,
          [document.id]: 'Не удалось удалить документ. ' + errorText(failure),
        }));
    } finally {
      removals.current.delete(document.id);
      if (!controller.signal.aborted)
        setPending((previous) => ({ ...previous, [document.id]: false }));
    }
  }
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
            {data && <p className="muted">Всего документов: {data.total}</p>}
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
        {error && data && (
          <ErrorBox
            message={'Не удалось обновить список. Показаны последние доступные данные. ' + error}
            retry={() => setRetry((value) => value + 1)}
          />
        )}
        {error && !data ? (
          <ErrorBox message={error} retry={() => setRetry((value) => value + 1)} />
        ) : !data ? (
          <div className="empty" role="status" style={{ minHeight: Math.min(limit, 10) * 48 }}>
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
                    pending={!!pending[document.id]}
                    error={deleteErrors[document.id]}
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
              type="button"
              className="text-button"
              onClick={() => setRetry((value) => value + 1)}
            >
              Обновить
            </button>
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
          onConfirm={() => void remove(deleting)}
        />
      )}
      <p className="footnote">
        Завершение отдельного этапа не означает завершения генеалогического исследования.
      </p>
    </>
  );
}
