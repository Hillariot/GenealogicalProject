import { useState } from 'react';
import { Link } from 'react-router-dom';
import { api } from '../api/client';
import { object } from '../structured/evidence';
import { textVersion } from '../ocr/versions';
import { useRequest } from '../persons/useRequest';
import { ScanViewer } from './ScanViewer';
import { ErrorBox } from './common';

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
  const did = String(ref.document_id || '');
  const pid = String(ref.page_id || '');
  const version = String(ref.input_version_id || '');
  const document = useRequest(did, (signal) => api.document(did, signal));
  const page = document.data?.pages.find((page) => page.id === pid);
  const labels: Record<string, string> = {
    repository: 'Архив',
    fond: 'Фонд',
    inventory: 'Опись',
    file: 'Дело',
    sheets: 'Листы',
    description: 'Описание',
  };
  const archive = Object.entries(object(ref.archive_description))
    .filter(([, value]) => value != null && value !== '')
    .map(([key, value]) => (labels[key] || key) + ': ' + String(value))
    .join(' · ');
  return (
    <section className="relation-source">
      <p className="person-source-title">
        <Link
          to={
            '/documents/' +
            encodeURIComponent(did) +
            (pid ? '?' + new URLSearchParams({ page_id: pid }) : '')
          }
        >
          {document.data?.title || 'Открыть документ-источник'}
        </Link>
      </p>
      {page && (
        <p>
          Страница {page.page_number}
          {page.archive_sheet && <> · лист {page.archive_sheet}</>}
        </p>
      )}
      {document.loading && <p role="status">Загружаем описание источника…</p>}
      {document.error && (
        <p className="warning">
          Описание источника недоступно.{' '}
          <button className="text-button" onClick={document.retry}>
            Повторить загрузку описания
          </button>
        </p>
      )}
      {!!ref.quote && <blockquote className="preserve">{String(ref.quote)}</blockquote>}
      <p>{archive || 'Архивные реквизиты не указаны'}</p>
      <details className="relationship-technical">
        <summary>Сведения о версии источника</summary>
        <small>
          Источник: {String(ref.source_id || 'не указан')} · Версия текста:{' '}
          {version || 'не указана'} · Версия извлечённых сведений:{' '}
          {String(ref.extraction_version_id || 'не указана')}
        </small>
      </details>
      <button className="text-button" aria-expanded={opened} onClick={() => setOpened(!opened)}>
        {opened ? 'Закрыть источник' : 'Открыть скан и исходный текст'}
      </button>
      {opened && (
        <>
          {document.error ? (
            <ErrorBox message={document.error} retry={document.retry} />
          ) : document.loading ? (
            <p role="status">Загружаем страницу…</p>
          ) : page ? (
            <ScanViewer page={page} />
          ) : (
            <p>Указанная страница не найдена в доступном документе.</p>
          )}
          <SourceText documentId={did} version={version} />
        </>
      )}
    </section>
  );
}
function SourceText({ documentId, version }: { documentId: string; version: string }) {
  const { data, error, loading, retry } = useRequest(documentId + ':' + version, (signal) =>
    version ? api.result(documentId, version, signal) : Promise.resolve(null),
  );
  return error ? (
    <ErrorBox message={error} retry={retry} />
  ) : loading ? (
    <p role="status">Загружаем исходную версию текста…</p>
  ) : (
    <pre className="source-text">
      {data
        ? (textVersion(data)?.text ?? 'Текст этой версии недоступен.')
        : 'Версия исходного текста не указана.'}
    </pre>
  );
}
