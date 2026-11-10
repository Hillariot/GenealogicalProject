import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, errorText, isAbort } from '../api/client';
import type { Page } from '../api/types';
import { object } from '../structured/evidence';
import { textVersion } from '../ocr/versions';
import { ScanViewer } from './ScanViewer';
import { ErrorBox } from './common';

// Only IDs are consumed. Untrusted source URLs never receive the session token.
export function RelationshipSources({ refs }: { refs: Record<string, unknown>[] }) {
  return (
    <div>
      {refs.length ? (
        refs.map((ref, index) => <Source key={index} refData={ref} />)
      ) : (
        <p>Источник не приложен; ручное утверждение не является архивным доказательством.</p>
      )}
    </div>
  );
}
function Source({ refData: ref }: { refData: Record<string, unknown> }) {
  const [opened, setOpened] = useState(false);
  const [page, setPage] = useState<Page | null>(null);
  const [text, setText] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const did = String(ref.document_id || '');
  const pid = String(ref.page_id || '');
  const version = String(ref.input_version_id || '');
  useEffect(() => {
    if (!opened) return;
    const controller = new AbortController();
    setError('');
    setPage(null);
    setText(null);
    void Promise.all([
      api.document(did, controller.signal),
      ...(version ? [api.result(did, version, controller.signal)] : []),
    ])
      .then(([doc, artifact]) => {
        if (controller.signal.aborted) return;
        setPage(doc.pages.find((item) => item.id === pid) || null);
        if (artifact) setText(textVersion(artifact)?.text ?? null);
      })
      .catch((error) => {
        if (!isAbort(error)) setError(errorText(error));
      });
    return () => controller.abort();
  }, [opened, did, pid, version, retry]);
  return (
    <section className="relation-source">
      <p>
        Документ{' '}
        <Link className="text-button" to={'/documents/' + encodeURIComponent(did)}>
          {did}
        </Link>{' '}
        · страница {page?.page_number ?? pid} · источник {String(ref.source_id || 'не указан')}
      </p>
      {!!ref.quote && <blockquote className="preserve">{String(ref.quote)}</blockquote>}
      <p>
        Архив:{' '}
        {Object.entries(object(ref.archive_description))
          .filter(([, value]) => value != null)
          .map(([key, value]) => key + ': ' + String(value))
          .join(' · ') || 'реквизиты не указаны'}
      </p>
      <small>
        OCR: {version || 'не указан'} · Извлечение:{' '}
        {String(ref.extraction_version_id || 'не указано')}
      </small>
      <button className="text-button" onClick={() => setOpened(!opened)}>
        {opened ? 'Закрыть источник' : 'Открыть скан и точный OCR'}
      </button>
      {opened && (
        <div>
          {error ? (
            <ErrorBox message={error} retry={() => setRetry(retry + 1)} />
          ) : (
            <>
              {page ? (
                <ScanViewer page={page} />
              ) : (
                <p role="status">Страница загружается или недоступна.</p>
              )}
              <pre className="source-text">{text ?? 'Текст этой версии недоступен.'}</pre>
            </>
          )}
        </div>
      )}
    </section>
  );
}
