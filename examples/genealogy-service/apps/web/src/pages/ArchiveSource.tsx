import { useEffect, useState } from 'react';
import { Link, useLocation, useParams, useSearchParams } from 'react-router-dom';
import { api, ApiError, errorText, isAbort } from '../api/client';
import type { SearchEvidence } from '../api/archiveSearch';
import { archiveLink, verifiedSpan } from '../api/archiveSearch';
import type { Artifact, Document } from '../api/types';
import { ArchiveLine, ErrorBox } from '../components/common';
import { ScanViewer } from '../components/ScanViewer';
import { textVersion } from '../ocr/versions';

export function ArchiveSource() {
  const { id = '' } = useParams();
  const [params] = useSearchParams();
  const location = useLocation();
  const pageId = params.get('page') || '';
  const versionId = params.get('version') || '';
  const [data, setData] = useState<{ document: Document; artifact: Artifact } | null>(null);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const e = location.state?.searchEvidence as SearchEvidence | undefined;
  const evidence =
    e?.document_id === id && e.page_id === pageId && e.input_version_id === versionId
      ? e
      : undefined;
  useEffect(() => {
    const c = new AbortController();
    setData(null);
    setError('');
    if (!pageId || !versionId) {
      setError('Для источника нужны страница и точная версия текста.');
      return;
    }
    void Promise.all([api.document(id, c.signal), api.result(id, versionId, c.signal)])
      .then(([document, artifact]) => {
        if (c.signal.aborted) return;
        if (
          !document.pages.some((p) => p.id === pageId) ||
          artifact.id !== versionId ||
          artifact.document_id !== id ||
          artifact.page_id !== pageId ||
          !textVersion(artifact)
        )
          throw new ApiError(409, 'Версия OCR не относится к выбранной странице.');
        setData({ document, artifact });
      })
      .catch((e) => {
        if (!c.signal.aborted && !isAbort(e)) setError(errorText(e));
      });
    return () => c.abort();
  }, [id, pageId, versionId, retry]);
  const text = data ? textVersion(data.artifact)?.text : null;
  const span = text != null && evidence ? verifiedSpan(text, evidence) : null;
  const archiveUrl = archiveLink(evidence?.source_url);
  const page = data?.document.pages.find((p) => p.id === pageId);
  return (
    <>
      <Link className="back-link" to={'/documents/' + encodeURIComponent(id)}>
        Карточка документа
      </Link>
      <p className="muted">
        Вернитесь назад в браузере, чтобы восстановить результаты и фильтры поиска.
      </p>
      {error && <ErrorBox message={error} retry={() => setRetry((v) => v + 1)} />}
      {!data && !error && <p role="status">Загружаем цитируемый источник…</p>}
      {data && page && (
        <>
          <h1>{data.document.title}</h1>
          <section className="panel relation-card">
            <h2>Архивный источник</h2>
            {archiveUrl && (
              <a href={archiveUrl} target="_blank" rel="noreferrer noopener">
                Открыть сайт архива
              </a>
            )}
            <p>
              Страница {page.page_number}
              {page.archive_sheet ? ' · лист ' + page.archive_sheet : ''}
            </p>
            <p>
              <ArchiveLine archive={data.document.archive_reference} />
            </p>
            <p className="warning">
              Открыта зафиксированная версия OCR: {versionId}. Она может отличаться от актуального
              текста документа.
            </p>
            {evidence && !evidence.current && (
              <p className="warning">
                Поисковый результат устарел. Показан именно его исторический текст.
              </p>
            )}
            {evidence && (
              <>
                <h3>Исходный фрагмент результата</h3>
                <blockquote className="preserve">{evidence.quote}</blockquote>
                <p>
                  {Object.entries(evidence.archive_description ?? {})
                    .filter(([, v]) => v != null)
                    .map(([k, v]) => k + ': ' + v)
                    .join(' · ')}
                </p>
              </>
            )}
          </section>
          <div className="review-columns">
            <ScanViewer key={page.id} page={page} />
            <section
              className="panel text-panel archive-source-text"
              aria-label="Цитируемая версия OCR"
            >
              <h2>Текст цитируемой версии</h2>
              <pre className="source-text">
                {text == null ? (
                  'Текст этой версии недоступен.'
                ) : span ? (
                  <>
                    {span.before}
                    <mark>{span.quote}</mark>
                    {span.after}
                  </>
                ) : (
                  text
                )}
              </pre>
              {evidence && !span && (
                <p className="warning">
                  Подсветка недоступна: координаты цитаты не подтверждены в этой версии.
                </p>
              )}
            </section>
          </div>
        </>
      )}
    </>
  );
}
