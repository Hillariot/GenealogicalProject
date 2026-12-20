import { useEffect, useState } from 'react';
import { Link, useNavigate, useParams, useLocation } from 'react-router-dom';
import { api, errorText, isAbort } from '../api/client';
import type { Document as DocumentData } from '../api/types';
import { useAuth } from '../auth/AuthProvider';
import { canEditDocument } from '../auth/documentAccess';
import { ArchiveLine, date, ErrorBox, kinds } from '../components/common';
import { OcrWorkspace } from '../components/OcrWorkspace';
import { useDraftGuard } from '../navigation/DraftGuard';
import { UploadForm } from '../components/UploadForm';
import { isStructuredImport } from '../ocr/versions';
export function NewDocument() {
  const navigate = useNavigate();
  return (
    <>
      <Link to="/documents" className="back-link">
        ← В каталог
      </Link>
      <header className="page-heading">
        <div>
          <p className="eyebrow">ПОПОЛНЕНИЕ АРХИВА</p>
          <h1>Новый документ</h1>
          <p className="muted">
            Загрузите фотографию, скан, многостраничный PDF, текстовый документ, GEDCOM, CSV или
            SQLite.
          </p>
        </div>
      </header>
      <section className="panel form-panel centered-form">
        <UploadForm
          onSuccess={(id) =>
            navigate('/documents/' + encodeURIComponent(id), {
              replace: true,
              state: { uploaded: true },
            })
          }
        />
      </section>
    </>
  );
}
export function DocumentPage() {
  const { id = '' } = useParams();
  const { user } = useAuth();
  const guard = useDraftGuard();
  const [document, setDocument] = useState<DocumentData | null>(null);
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  const { hash } = useLocation();
  useEffect(() => {
    if (document && hash === '#ocr') {
      const section = window.document.getElementById('ocr');
      section?.scrollIntoView?.({ block: 'start' });
      section?.focus({ preventScroll: true });
    }
  }, [document, hash]);
  const [notice, setNotice] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    setDocument(null);
    setError('');
    void api
      .document(id, controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) setDocument(result);
      })
      .catch((error) => {
        if (!isAbort(error)) setError(errorText(error));
      });
    return () => controller.abort();
  }, [id, revision]);
  if (error)
    return (
      <>
        <Link to="/documents" className="back-link">
          ← В каталог
        </Link>
        <ErrorBox message={error} retry={() => setRevision((value) => value + 1)} />
      </>
    );
  if (!document)
    return (
      <div role="status" className="empty">
        Загружаем документ…
      </div>
    );
  const imported = document.pages.some((page) => isStructuredImport(page.original_file.mime_type));
  const nextPage = Math.max(0, ...document.pages.map((page) => page.page_number)) + 1;
  return (
    <>
      <Link to="/documents" className="back-link">
        ← В каталог
      </Link>
      <header className="page-heading">
        <div>
          <p className="eyebrow">{kinds[document.kind]}</p>
          <h1>{document.title}</h1>
          <span className="badge neutral">
            {document.visibility === 'private' ? 'Приватный документ' : 'Общий документ'}
          </span>
          <p className="muted">
            Загружен {date(document.created_at)} · {document.pages.length} стр.
          </p>
        </div>
      </header>
      <section className="panel document-description">
        <h2>Архивное описание</h2>
        <p>
          <ArchiveLine archive={document.archive_reference} />
        </p>
        {document.description && <p className="preserve">{document.description}</p>}
        {document.archive_reference?.description && (
          <p className="preserve">{document.archive_reference.description}</p>
        )}
      </section>
      <p>
        <Link className="text-button" to={'/relationships?document_id=' + encodeURIComponent(id)}>
          Родственные связи этого документа
        </Link>
        <Link className="text-button" to={'/search?' + new URLSearchParams({ document: id })}>
          Поиск в этом документе
        </Link>
      </p>
      <OcrWorkspace key={id} document={document} />
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}
      {canEditDocument(user, document) && !imported && (
        <details className="panel form-panel add-page">
          <summary>Добавить страницу</summary>
          {guard.dirty ? (
            <p className="warning">
              Сначала сохраните правки OCR или явно откажитесь от них перед добавлением страницы.
            </p>
          ) : (
            <UploadForm
              key={document.pages.length}
              documentId={id}
              nextPage={nextPage}
              onSuccess={() => {
                setNotice('Все страницы файла сохранены.');
                setRevision((value) => value + 1);
              }}
            />
          )}
        </details>
      )}
    </>
  );
}
