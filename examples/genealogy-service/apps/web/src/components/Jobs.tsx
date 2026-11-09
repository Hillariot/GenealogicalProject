import type { Job } from '../api/types';
import { useJobs } from '../hooks/useJobs';
import { ErrorBox } from './common';
const status = {
  queued: 'В очереди',
  running: 'Выполняется',
  completed: 'Этап завершён',
  failed: 'Ошибка',
};
const names = {
  recognition: 'Распознавание',
  extraction: 'Извлечение сведений',
  genealogy: 'Генеалогический этап',
  integration: 'Интеграция',
};
export function JobBadge({ job }: { job: Job }) {
  return <span className={'badge ' + job.status}>{status[job.status]}</span>;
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
        <small>
          {names[latest.kind]} · {latest.stage}
        </small>
      </div>
    );
  }
  return (
    <div className="jobs">
      <p className="muted">
        Здесь показаны отдельные задания. Полный цикл генеалогической обработки ещё не завершён.
      </p>
      {jobs.map((job) => (
        <article className="job" key={job.id}>
          <div className="section-title">
            <h3>{names[job.kind]}</h3>
            <JobBadge job={job} />
          </div>
          <p>
            Текущий этап: <code>{job.stage}</code>
          </p>
          <small>
            Попытки: {job.attempt_count} / {job.max_attempts}
          </small>
          {!job.processing_enabled && ['queued', 'running'].includes(job.status) && (
            <p className="muted">Обработчик выключен на сервере. Задание ожидает его включения.</p>
          )}
          {job.error && <ErrorBox message={job.error} />}
          {job.dispatch_error && <ErrorBox message={'Доставка задания: ' + job.dispatch_error} />}
          {job.rerun_requested && <p className="muted">Сервер запросил повторную обработку.</p>}
        </article>
      ))}
      <button className="text-button" onClick={refresh}>
        Обновить состояние
      </button>
    </div>
  );
}
