import { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, ApiError, errorText, isAbort } from '../api/client';
import type { Artifact, Document, Job, StructuredResult } from '../api/types';
import { useAuth } from '../auth/AuthProvider';
import { canEditDocument } from '../auth/documentAccess';
import { useDraftGuard } from '../navigation/DraftGuard';
import {
  currentTextVersion,
  isStructuredImport,
  pageVersions,
  reprocessInputs,
  textVersion,
  versionLabel,
} from '../ocr/versions';
import { useJobs } from '../hooks/useJobs';
import { ErrorBox } from './common';
import { JobBadge, JobFeedback, jobNames, jobStage } from './Jobs';
import { ScanViewer } from './ScanViewer';
import { OcrEditor } from './OcrEditor';
import { StructuredReviewPanel } from './StructuredReviewPanel';

export function OcrWorkspace({ document }: { document: Document }) {
  const pages = [...document.pages].sort((a, b) => a.page_number - b.page_number);
  const [pageId, setPageId] = useState(pages[0]?.id || '');
  const [versions, setVersions] = useState<Artifact[]>([]);
  const [selected, setSelected] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [historyError, setHistoryError] = useState('');
  const [structured, setStructured] = useState<StructuredResult | null>(null);
  const [structuredError, setStructuredError] = useState('');
  const [revision, setRevision] = useState(0);
  const [structuredRevision, setStructuredRevision] = useState(-1);
  const [notice, setNotice] = useState('');
  const [reprocessing, setReprocessing] = useState(false);
  const [processError, setProcessError] = useState('');
  const [submittedJob, setSubmittedJob] = useState<Job | null>(null);
  const processController = useRef<AbortController | null>(null);
  const processLock = useRef(false);
  const completedJobs = useRef(new Set<string>());
  const initializedJobs = useRef(false);
  const { user } = useAuth();
  const canEdit = canEditDocument(user, document);
  const guard = useDraftGuard();
  const { jobs, error: jobsError, refresh: refreshJobs } = useJobs(document.id, revision);
  const page = pages.find((value) => value.id === pageId) || pages[0];
  const isText = page && !page.original_file.mime_type.startsWith('image/');
  const imported = isStructuredImport(page?.original_file.mime_type);
  const missingExtraction = structured?.pages.some((item) => item.status !== 'available');
  const available = pageVersions(versions, page?.id || '');
  const current = available.find(
    (value) => value.artifact.id === selected[page?.id || ''],
  )?.artifact;
  const inputIds = reprocessInputs(pages, versions, selected);
  const polledJob = jobs?.find((job) => job.id === submittedJob?.id);
  const displayedJob =
    polledJob && submittedJob && polledJob.attempt_count >= submittedJob.attempt_count
      ? polledJob
      : submittedJob;
  const sourceReviewJob =
    jobs?.find(
      (job) =>
        job.semantic_progress?.engine === '4.0' && job.semantic_source_version === current?.id,
    ) ?? (displayedJob?.semantic_source_version === current?.id ? displayedJob : null);

  const activeJobs =
    jobs?.some((job) => ['queued', 'running'].includes(job.status)) ||
    (displayedJob && ['queued', 'running'].includes(displayedJob.status));
  // The retained projection remains readable, but it does not authorize an
  // edit while a new projection is loading or a processing job may replace it.
  // Also close the render gap before the completed-job effect requests reload.
  const completionNeedsReload =
    initializedJobs.current &&
    jobs?.some(
      (job) =>
        ['completed', 'failed'].includes(job.status) &&
        !completedJobs.current.has(job.id + ':' + job.attempt_count + ':' + job.status),
    );
  const structuredLoading =
    structuredRevision !== revision || !!activeJobs || !!completionNeedsReload;
  const canStart =
    jobs !== null &&
    !jobsError &&
    !activeJobs &&
    !guard.dirty &&
    !reprocessing &&
    !loading &&
    !historyError;
  const missingText =
    !loading && !historyError && pages.some((page) => !currentTextVersion(versions, page.id));
  const reload = useCallback(() => setRevision((value) => value + 1), []);
  useEffect(() => {
    const request = new AbortController();
    setLoading(true);
    setHistoryError('');
    setStructuredError('');
    setStructuredRevision(-1);
    void api
      .allResults(document.id, request.signal)
      .then((result) => {
        if (request.signal.aborted) return;
        setVersions(result);
        setSelected((previous) => {
          const next = { ...previous };
          for (const page of document.pages) {
            const selected = result.find((version) => version.id === next[page.id]);
            const usable = currentTextVersion(result, page.id);
            if (
              !selected ||
              (selected.kind === 'recognition' && usable && textVersion(selected)?.text === null)
            )
              next[page.id] =
                usable?.artifact.id || pageVersions(result, page.id)[0]?.artifact.id || '';
          }
          return next;
        });
      })
      .catch((error) => {
        if (!request.signal.aborted && !isAbort(error)) {
          setHistoryError(errorText(error));
          if (error instanceof ApiError && [401, 403, 404].includes(error.status)) setVersions([]);
        }
      })
      .finally(() => {
        if (!request.signal.aborted) setLoading(false);
      });
    void api
      .structured(document.id, request.signal)
      .then((value) => {
        if (!request.signal.aborted) setStructured(value);
      })
      .catch((error) => {
        if (!request.signal.aborted && !isAbort(error)) {
          setStructuredError(errorText(error));
          if (error instanceof ApiError && [401, 403, 404].includes(error.status))
            setStructured(null);
        }
      })
      .finally(() => {
        if (!request.signal.aborted) setStructuredRevision(revision);
      });
    return () => request.abort();
  }, [document.id, document.pages, revision]);
  useEffect(() => {
    if (!jobs) return;
    let changed = false;
    for (const job of jobs)
      if (['completed', 'failed'].includes(job.status)) {
        const key = job.id + ':' + job.attempt_count + ':' + job.status;
        if (!completedJobs.current.has(key)) {
          completedJobs.current.add(key);
          changed = true;
        }
      }
    if (changed && initializedJobs.current) reload();
    initializedJobs.current = true;
  }, [jobs, reload]);
  useEffect(() => () => processController.current?.abort(), []);
  const choose = (targetPage: string, version: string) => {
    const action = () => {
      setSelected((value) => ({ ...value, [targetPage]: version }));
      setNotice('');
    };
    if (targetPage === page?.id && version !== current?.id) guard.request(action);
    else action();
  };
  async function startProcessing(action: 'integration' | 'extraction' | { retryJobId: string }) {
    const kind = typeof action === 'string' ? action : 'retry';
    if (!canStart || processLock.current || !canEdit) return;
    if (kind === 'extraction' && !inputIds) return;
    processLock.current = true;
    setReprocessing(true);
    setProcessError('');
    setNotice('');
    setSubmittedJob(null);
    const controller = new AbortController();
    processController.current = controller;
    const { signal } = controller;
    try {
      let job: Job;
      if (typeof action !== 'string') {
        job = await api.retryJob(action.retryJobId, signal);
      } else if (kind === 'integration') {
        job = await api.processDocument(document.id, signal);
      } else {
        // Refresh document + history before enqueue to detect pages added elsewhere.
        const fresh = await api.document(document.id, signal);
        const freshHistory = await api.allResults(document.id, signal);
        const checked = reprocessInputs(fresh.pages, freshHistory, selected);
        if (!checked || fresh.pages.length !== pages.length)
          throw new ApiError(
            409,
            'Состав страниц изменился или текст недоступен. Обновите карточку и выберите версии для всех страниц.',
          );
        job = await api.reprocess(document.id, checked, signal);
      }
      if (signal.aborted) return;
      setSubmittedJob(job);
      const messages = {
        integration: 'Обработка документа поставлена в очередь.',
        extraction:
          'Повторное извлечение поставлено в очередь. Входные версии зафиксированы сервером.',
        retry: 'Новая попытка задания поставлена в очередь.',
      };
      setNotice(messages[kind]);
      setStructured(null);
      reload();
    } catch (error) {
      if (!isAbort(error)) setProcessError(errorText(error));
    } finally {
      processLock.current = false;
      setReprocessing(false);
    }
  }
  if (!page)
    return (
      <section id="ocr" tabIndex={-1} className="panel detail-panel">
        <p>У документа пока нет страниц.</p>
      </section>
    );
  const extracted = structured?.pages.find((item) => item.page_id === page.id);
  let extractionState = 'Получаем состояние извлечения…';
  if (guard.dirty)
    extractionState = 'Текст изменён, но ещё не сохранён. Извлечение не относится к этим правкам.';
  else if (extracted?.status === 'stale')
    extractionState = 'Извлечение устарело после изменения текста.';
  else if (extracted?.status === 'not_extracted')
    extractionState = 'Сведения из этой страницы ещё не извлечены.';
  else if (extracted?.status === 'available')
    extractionState =
      extracted.input_version_id === current?.id
        ? 'Извлечение соответствует выбранной сохранённой версии.'
        : 'Извлечение относится к другой версии текста.';
  return (
    <section
      id="ocr"
      tabIndex={-1}
      className="ocr-workspace"
      aria-label={isText ? 'Проверка текста' : 'Проверка OCR'}
    >
      <div className="review-heading">
        <div>
          <p className="eyebrow">ПРОВЕРКА ПЕРВОИСТОЧНИКА</p>
          <h2>{isText ? 'Файл и текст' : 'Скан и текст'}</h2>
        </div>
        <span className="muted">
          Страниц с текстом:{' '}
          {
            pages.filter((page) =>
              pageVersions(versions, page.id).some((value) => value.text !== null),
            ).length
          }{' '}
          / {pages.length} стр.
        </span>
      </div>
      <nav className="page-navigation" aria-label="Страницы документа">
        <button
          disabled={pages[0].id === page.id}
          onClick={() =>
            guard.request(() =>
              setPageId(pages[pages.findIndex((value) => value.id === page.id) - 1].id),
            )
          }
        >
          ← Предыдущая
        </button>
        <label>
          Страница
          <select
            value={page.id}
            onChange={(event) => {
              const id = event.target.value;
              guard.request(() => setPageId(id));
            }}
          >
            {pages.map((item) => (
              <option key={item.id} value={item.id}>
                Страница {item.page_number}
                {item.archive_sheet ? ' · лист ' + item.archive_sheet : ''}
              </option>
            ))}
          </select>
        </label>
        <button
          disabled={pages[pages.length - 1].id === page.id}
          onClick={() =>
            guard.request(() =>
              setPageId(pages[pages.findIndex((value) => value.id === page.id) + 1].id),
            )
          }
        >
          Следующая →
        </button>
      </nav>
      <div className="review-columns">
        {isText ? (
          <section className="panel scan-viewport" tabIndex={-1}>
            <h2>Исходный файл</h2>
            <a
              href={
                '/api/v1/documents/' +
                encodeURIComponent(document.id) +
                '/pages/' +
                encodeURIComponent(page.id) +
                '/original'
              }
              download
            >
              Скачать оригинал
            </a>
          </section>
        ) : (
          <ScanViewer key={page.id} page={page} />
        )}
        <section
          className="panel text-panel"
          aria-label={isText ? 'Текст файла' : 'Распознанный текст'}
        >
          <div className="text-toolbar">
            <h2>{isText ? 'Текст файла' : 'Распознанный текст'}</h2>
            <button className="text-button" disabled={loading} onClick={reload}>
              Обновить историю
            </button>
          </div>
          {historyError && <ErrorBox message={'История текста: ' + historyError} retry={reload} />}
          {loading && (
            <p role="status" className="muted">
              Загружаем версии текста…
            </p>
          )}
          {!!available.length && (
            <label className="version-select">
              История версий
              <select
                value={current?.id || ''}
                onChange={(event) => choose(page.id, event.target.value)}
              >
                {available.map((value) => (
                  <option key={value.artifact.id} value={value.artifact.id}>
                    {versionLabel(value.artifact)}
                  </option>
                ))}
              </select>
            </label>
          )}
          {current ? (
            <OcrEditor
              key={page.id + ':' + current.id}
              version={current}
              readOnly={imported || !canEdit}
              onRefresh={reload}
              onSaved={(saved) => {
                setVersions((value) => [saved, ...value.filter((item) => item.id !== saved.id)]);
                setSelected((value) => ({ ...value, [page.id]: saved.id }));
                setStructured(null);
                setNotice(
                  isText
                    ? 'Исправление сохранено новой версией. Исходный текст доступен в истории.'
                    : 'Исправление сохранено новой версией. Исходный OCR доступен в истории.',
                );
                reload();
              }}
            />
          ) : (
            !loading &&
            !historyError && (
              <div className="no-ocr">
                <h3>Для этой страницы пока нет распознанного текста</h3>
                <p>
                  Оригинал доступен слева. Результат появится после распознавания; успешное
                  завершение других страниц не означает завершения этой.
                </p>
              </div>
            )
          )}
          {structuredError ? (
            <ErrorBox message={'Состояние извлечения: ' + structuredError} retry={reload} />
          ) : (
            <p
              className={
                'extraction-state ' +
                (guard.dirty || extracted?.status === 'stale' ? 'warning' : '')
              }
              role="status"
            >
              {extractionState}
            </p>
          )}
        </section>
      </div>
      {sourceReviewJob?.semantic_progress?.engine === '4.0' &&
        current &&
        sourceReviewJob.semantic_source_version === current.id &&
        sourceReviewJob.semantic_progress.review_items?.map((item, i) => {
          const original = available.find((v) => v.artifact.id === current.id)?.text;
          if (!original || item.end > Array.from(original).length) return null;
          return (
            <details key={[sourceReviewJob.id, item.start, item.kind, i].join('-')}>
              <summary>
                Открыть первоисточник · символы {item.start}–{item.end}
              </summary>
              <blockquote style={{ whiteSpace: 'pre-wrap' }}>
                {Array.from(original).slice(item.start, item.end).join('')}
              </blockquote>
            </details>
          );
        })}
      <StructuredReviewPanel
        key={page.id}
        documentId={document.id}
        readOnly={!canEdit}
        pageId={page.id}
        pageNumber={page.page_number}
        data={structuredError ? undefined : extracted}
        textVersionId={current?.id}
        loading={structuredLoading}
        revision={revision}
        onRefresh={reload}
        onSource={() => {
          const target = window.document.querySelector<HTMLElement>('.scan-viewport');
          target?.scrollIntoView({ behavior: 'smooth', block: 'center' });
          target?.focus();
        }}
      />
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}
      {!imported && (
        <section className="panel reprocess-panel">
          {missingText && document.kind !== 'other' && canEdit && (
            <button
              className="primary"
              onClick={() => void startProcessing('integration')}
              disabled={!canStart}
            >
              Обработать документ
            </button>
          )}
          <h2>
            {isText && missingExtraction ? 'Извлечение сведений' : 'Повторное извлечение сведений'}
          </h2>
          <p className="muted">
            Выберите сохранённый текст для каждой страницы. Повторное извлечение использует эти
            версии и не запускает новое распознавание сканов.
          </p>
          <div className="reprocess-inputs">
            {pages.map((item) => (
              <label key={item.id}>
                Текст страницы {item.page_number}
                <select
                  aria-label={'Версия для страницы ' + item.page_number}
                  value={selected[item.id] || ''}
                  onChange={(event) => choose(item.id, event.target.value)}
                  disabled={reprocessing}
                >
                  {!selected[item.id] && <option value="">Нет выбранного текста</option>}
                  {pageVersions(versions, item.id).map((value) => (
                    <option key={value.artifact.id} value={value.artifact.id}>
                      {versionLabel(value.artifact)}
                      {value.text === null ? ' · нет текста' : ''}
                    </option>
                  ))}
                </select>
              </label>
            ))}
          </div>
          {!inputIds && (
            <p className="warning">Для запуска нужна одна версия с текстом для каждой страницы.</p>
          )}
          {guard.dirty && (
            <p className="warning">Сначала сохраните правки или явно откажитесь от них.</p>
          )}
          {jobsError && <ErrorBox message={'Задания: ' + jobsError} retry={refreshJobs} />}
          <div className="job-summary">
            {jobs?.map((job) => {
              const failure = job.attempts.at(-1)?.failure_code;
              const extractionPartial =
                failure === 'EXTRACTION_PARTIAL' || job.semantic_outcome === 'partial';
              const relationshipRetry =
                !extractionPartial &&
                (job.kind === 'genealogy' ||
                  failure === 'RELATIONSHIPS_PARTIAL' ||
                  failure === 'RELATIONSHIPS_CANCELLED');
              return (
                <div key={job.id}>
                  <JobBadge job={job} />
                  <span>
                    {jobNames[job.kind]} · {jobStage(job)}
                  </span>
                  <JobFeedback job={job} />
                  {canEdit &&
                    job.status === 'failed' &&
                    (job.attempt_count < job.max_attempts ? (
                      <button
                        disabled={
                          !canStart ||
                          Boolean(job.semantic_progress?.exhausted_reason && !relationshipRetry)
                        }
                        onClick={() => void startProcessing({ retryJobId: job.id })}
                      >
                        {relationshipRetry
                          ? 'Повторить этап связей'
                          : extractionPartial
                            ? 'Продолжить извлечение сведений'
                            : 'Повторить обработку'}
                      </button>
                    ) : (
                      <small>
                        Лимит попыток исчерпан. Можно запустить обработку заново кнопкой ниже.
                      </small>
                    ))}
                  {extractionPartial && job.status === 'failed' && (
                    <p className="warning">
                      Извлечение не завершено. Проверенные сведения доступны для просмотра.{' '}
                      <Link
                        to={
                          '/tree?' +
                          new URLSearchParams({ document_id: document.id, mode: 'overview' })
                        }
                      >
                        Открыть доступное дерево
                      </Link>
                    </p>
                  )}
                </div>
              );
            })}
          </div>
          {displayedJob && (
            <p role="status">
              Задание <JobBadge job={displayedJob} />
            </p>
          )}
          {processError && <ErrorBox message={processError} />}
          {canEdit ? (
            <button
              className="primary"
              onClick={() => void startProcessing('extraction')}
              disabled={!inputIds || !canStart}
            >
              {reprocessing
                ? 'Ставим в очередь…'
                : isText && missingExtraction
                  ? 'Извлечь сведения'
                  : 'Повторно извлечь сведения'}
            </button>
          ) : (
            <p className="muted">Запуск повторного извлечения доступен исследователю.</p>
          )}
        </section>
      )}
    </section>
  );
}
