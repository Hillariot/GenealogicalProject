import { useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { api, errorText, isAbort } from '../api/client';
import type { Document as DocumentData } from '../api/types';
import { useAuth } from '../auth/AuthProvider';
import { ArchiveLine, date, ErrorBox, kinds } from '../components/common';
import { Jobs } from '../components/Jobs';
import { UploadForm } from '../components/UploadForm';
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
            Начните с первого скана. Остальные страницы можно добавить в карточке.
          </p>
        </div>
      </header>
      <section className="panel form-panel">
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
  const [document, setDocument] = useState<DocumentData | null>(null);
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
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
          <p className="muted">
            Загружен {date(document.created_at)} · {document.pages.length} стр.
          </p>
        </div>
      </header>
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}
      <div className="detail-grid">
        <section className="panel detail-panel">
          <h2>Архивное описание</h2>
          <p>
            <ArchiveLine archive={document.archive_reference} />
          </p>
          {document.description && <p className="preserve">{document.description}</p>}
          {document.archive_reference?.description && (
            <p className="preserve">{document.archive_reference.description}</p>
          )}
          <h3>Страницы документа</h3>
          <ol className="pages-list">
            {document.pages.map((page) => (
              <li key={page.id}>
                <span className="page-symbol">▤</span>
                <div>
                  <strong>Страница {page.page_number}</strong>
                  <small>
                    {page.archive_sheet ? 'Лист ' + page.archive_sheet : 'Лист не указан'}
                    {page.scan_number && ' · Скан ' + page.scan_number}
                  </small>
                </div>
                <span className="muted">
                  {page.original_file.mime_type.replace('image/', '').toUpperCase()}
                  <small>{Math.ceil(page.original_file.size_bytes / 1024)} КиБ</small>
                </span>
              </li>
            ))}
          </ol>
        </section>
        <section className="panel detail-panel">
          <div className="section-title">
            <h2>Обработка</h2>
            <span className="live-dot" aria-hidden="true" />
          </div>
          <Jobs documentId={id} revision={revision} />
        </section>
      </div>
      {user?.role === 'researcher' && (
        <section className="panel form-panel">
          <h2>Добавить страницу</h2>
          <UploadForm
            key={document.pages.length}
            documentId={id}
            nextPage={nextPage}
            onSuccess={() => {
              setNotice('Страница сохранена.');
              setRevision((value) => value + 1);
            }}
          />
        </section>
      )}
    </>
  );
}
