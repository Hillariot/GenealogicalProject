import type { Job } from '../api/types';
import { useJobs } from '../hooks/useJobs';
import { ErrorBox } from './common';
const status = {
  queued: 'В очереди',
  running: 'Выполняется',
  completed: 'Этап завершён',
  failed: 'Ошибка',
};
export const jobNames = {
  recognition: 'Распознавание',
  extraction: 'Извлечение сведений',
  genealogy: 'Генеалогический этап',
  integration: 'Интеграция',
};
export const jobStage = (job: Job) =>
  ({
    pending: 'Ожидает обработки',
    awaiting_handler: 'Ожидает включения обработки',
    handler_running: 'Обработка документа',
    handler_error: 'Обработка не завершена',
    worker_interrupted: 'Обработка прервана',
    recognition: 'Распознавание текста',
    person_mentions: 'Выделение имён и сведений',
    extraction: 'Извлечение сведений',
    relationships: 'Проверка родственных связей',
    structured_records: 'Сохранение сведений',
    genealogy_tree: 'Подготовка семейных связей',
    handler_completed: 'Обработка завершена',
  })[job.stage] ||
  jobNames[job.kind] ||
  'Обработка документа';

const processingErrors: Record<string, string> = {
  'Qwen server is not configured or temporarily unavailable':
    'Сервис извлечения сведений сейчас недоступен. Распознанный текст сохранён. Повторите обработку позже; если ошибка сохраняется, обратитесь к администратору.',
  'Qwen extraction is disabled':
    'Извлечение сведений пока не включено. Распознанный текст доступен для просмотра и правки. Обратитесь к администратору для включения обработки.',
  'Remote page recognition is temporarily unavailable':
    'Сервис распознавания текста временно недоступен. Документ сохранён. Повторите обработку позже.',
  'One or more pages could not be recognized':
    'Не удалось распознать часть страниц. Проверьте качество сканов и повторите распознавание.',
  'Some pages require review; full pipeline did not complete':
    'Часть страниц требует проверки. Откройте сохранённый текст и проверьте его перед повторной обработкой.',
  'Page recognition exceeded its time limit':
    'Распознавание заняло слишком много времени. Повторите попытку позже или загрузите менее крупный скан.',
  'Processing handler is not available':
    'Обработка пока недоступна. Документ сохранён; обратитесь к администратору.',
  'Qwen reached its generation limit before returning a complete result':
    'Не удалось обработать весь текст за одну попытку. Доступные результаты сохранены. Попробуйте обработать страницы по отдельности.',
  "A source record exceeds Qwen's context budget":
    'Текст слишком велик для обработки за одну попытку. Попробуйте обработать страницы по отдельности.',
  'Qwen returned invalid or unsupported extraction evidence':
    'Не удалось проверить извлечённые сведения. Распознанный текст сохранён. Повторите извлечение позже.',
};
export const processingError = (error: string) =>
  processingErrors[error] ||
  'Не удалось завершить обработку. Документ и ранее полученные результаты сохранены. Повторите попытку позже; если ошибка сохраняется, обратитесь к администратору.';
export function JobBadge({ job }: { job: Job }) {
  return <span className={'badge ' + job.status}>{status[job.status]}</span>;
}
export function JobFeedback({ job }: { job: Job }) {
  const active = job.status === 'queued' || job.status === 'running';
  const lastFailure = job.attempts.filter((attempt) => attempt.status === 'failed').at(-1);
  return (
    <>
      <small>
        Попытки: {job.attempt_count} / {job.max_attempts}
      </small>
      {active && !job.processing_enabled && (
        <p className="muted">
          Автоматическая обработка пока недоступна. Документ сохранён. Обратитесь к администратору.
        </p>
      )}
      {active && lastFailure?.error && (
        <p className="muted">
          Предыдущая попытка не завершена. {processingError(lastFailure.error)} Новая попытка
          ожидает выполнения.
        </p>
      )}
      {job.error && <ErrorBox message={processingError(job.error)} />}
      {job.dispatch_error && (
        <ErrorBox message="Очередь обработки временно недоступна. Документ сохранён; система попробует продолжить автоматически. Обновите состояние позже." />
      )}
      {job.rerun_requested && <p className="muted">Запланирована обработка новых данных.</p>}
    </>
  );
}
export function Jobs({
  documentId,
  revision = 0,
  compact = false,
}: {
  documentId: string;
  revision?: number;
  compact?: boolean;
}) {
  const { jobs, error, refresh } = useJobs(documentId, revision);
  if (error) return <ErrorBox message={'Состояние обработки: ' + error} retry={refresh} />;
  if (!jobs)
    return (
      <span className="muted" role="status">
        Получаем состояние…
      </span>
    );
  if (!jobs.length) return <span className="badge neutral">Заданий пока нет</span>;
  if (compact) {
    const active = jobs.find((job) => job.status === 'running' || job.status === 'queued');
    const latest = active || [...jobs].sort((a, b) => b.created_at.localeCompare(a.created_at))[0];
    return (
      <div>
        <JobBadge job={latest} />
        <small>{jobStage(latest)}</small>
      </div>
    );
  }
  return (
    <div className="jobs">
      <p className="muted">
        Распознавание текста и извлечение сведений — отдельные этапы. Проверьте полученные сведения
        по оригиналу.
      </p>
      {jobs.map((job) => (
        <article className="job" key={job.id}>
          <div className="section-title">
            <h3>{jobNames[job.kind]}</h3>
            <JobBadge job={job} />
          </div>
          <p>Текущий этап: {jobStage(job)}</p>
          <JobFeedback job={job} />
        </article>
      ))}
      <button className="text-button" onClick={refresh}>
        Обновить состояние
      </button>
    </div>
  );
}
