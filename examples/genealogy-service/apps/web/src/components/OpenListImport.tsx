import { useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, errorText } from '../api/client';
import type { OpenListImportPreview, OpenListImportRead } from '../api/openlist';
import { useRequest } from '../persons/useRequest';
import { ErrorBox } from './common';
import {
  historicalFactLabel,
  historicalValueText,
  OpenListAttribution,
  OpenListSourceLink,
} from './OpenListRecord';

function Selection({ plan }: { plan: OpenListImportPreview }) {
  const [selected, setSelected] = useState<string[]>([]);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [receipt, setReceipt] = useState<OpenListImportRead>();
  const previous = useRef<{ value: string; id: string } | null>(null);
  const { provenance, items } = plan;

  async function confirm() {
    if (pending || receipt || !selected.length) return;
    const ids = [...selected].sort();
    const key = JSON.stringify(ids);
    if (previous.current?.value !== key) previous.current = { value: key, id: crypto.randomUUID() };
    setError('');
    setPending(true);
    try {
      setReceipt(
        await api.confirmOpenListImport({
          review_id: plan.review_id,
          request_id: previous.current.id,
          preview_sha256: plan.preview_sha256,
          assertion_ids: ids,
        }),
      );
    } catch (failure) {
      setError(errorText(failure));
    } finally {
      setPending(false);
    }
  }

  return (
    <>
      <p>
        <OpenListSourceLink url={provenance.source.url}>
          {provenance.source.title}
        </OpenListSourceLink>
        {' · Страница '}
        {provenance.source.page_id}
        {' · Редакция '}
        {provenance.revision_id}
      </p>
      {provenance.provenance_details?.snapshot && (
        <p className="warning">
          Импортируется проверенная архивная редакция из снимка от{' '}
          {provenance.provenance_details.snapshot.captured_at.slice(0, 10)}. Данные могут быть
          устаревшими.
        </p>
      )}
      <OpenListAttribution data={provenance} />
      {items.length === 0 ? (
        <p>В редакции нет сведений для импорта.</p>
      ) : (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            void confirm();
          }}
        >
          <fieldset disabled={pending || !!receipt}>
            <legend>Выберите отдельные сведения</legend>
            <p>При расхождении выбранное свидетельство будет добавлено рядом с существующим.</p>
            {items.map(({ assertion, already_imported, differing_values }) => (
              <div className="relation-source" key={assertion.id}>
                <label>
                  <input
                    type="checkbox"
                    checked={selected.includes(assertion.id)}
                    disabled={
                      already_imported ||
                      (selected.length >= 100 && !selected.includes(assertion.id))
                    }
                    onChange={(event) => {
                      const checked = event.target.checked;
                      setSelected((ids) =>
                        checked ? [...ids, assertion.id] : ids.filter((id) => id !== assertion.id),
                      );
                    }}
                  />{' '}
                  {historicalFactLabel(assertion.predicate)} —{' '}
                  {historicalValueText(assertion.value)}
                </label>
                {already_imported && <p className="muted">Уже импортировано.</p>}
                {!!differing_values.length && (
                  <p className="warning">
                    Расхождение с сохранёнными сведениями.{' '}
                    {differing_values.map((entry) => historicalValueText(entry.value)).join('; ')}
                  </p>
                )}
                {assertion.contradicts_ids.length > 0 && (
                  <p className="warning">В источнике есть противоречивые значения.</p>
                )}
                <blockquote>{assertion.quote}</blockquote>
              </div>
            ))}
            <button className="primary" type="submit" disabled={!selected.length}>
              Импортировать выбранное ({selected.length})
            </button>
          </fieldset>
        </form>
      )}
      {pending && <p role="status">Сохраняем выбранные свидетельства…</p>}
      {error && <ErrorBox message={error} />}
      {receipt && (
        <>
          <p role="status">
            Импортировано сведений: {receipt.imported.length}.{' '}
            {receipt.document_id && (
              <Link to={'/documents/' + encodeURIComponent(receipt.document_id)}>
                Открыть документ-источник
              </Link>
            )}
          </p>
          <OpenListAttribution data={receipt.provenance} />
          <a
            download={`openlist-${receipt.id}.json`}
            href={
              'data:application/json;charset=utf-8,' +
              encodeURIComponent(JSON.stringify(receipt, null, 2))
            }
          >
            Скачать квитанцию JSON
          </a>
        </>
      )}
    </>
  );
}

function ImportPreview({ reviewId }: { reviewId: string }) {
  const request = useRequest(reviewId, (signal) => api.previewOpenListImport(reviewId, signal));
  return (
    <>
      {request.loading && <p role="status">Проверяем редакцию и готовим предпросмотр…</p>}
      {request.error && <ErrorBox message={request.error} retry={request.retry} />}
      {request.data && <Selection plan={request.data} />}
    </>
  );
}

export function OpenListImportPanel({ reviewId }: { reviewId: string }) {
  const [preview, setPreview] = useState(0);
  return (
    <section aria-label="Импорт сведений OpenList" className="relation-card">
      <h3>Импорт подтверждённых сведений</h3>
      <button type="button" onClick={() => setPreview((value) => value + 1)}>
        {preview ? 'Обновить предпросмотр импорта' : 'Открыть предпросмотр импорта'}
      </button>
      {preview > 0 && <ImportPreview key={preview} reviewId={reviewId} />}
    </section>
  );
}
