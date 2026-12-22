import { useState } from 'react';
import { useAuth } from '../auth/AuthProvider';
import { api, errorText } from '../api/client';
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
export const jobStage = (job: Pick<Job, 'kind' | 'stage'>) =>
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

const semanticPhases = {
  segmentation: 'Разбиение текста',
  restoring: 'Восстановление сохранённых результатов',
  extraction: 'Извлечение кандидатов',
  grounding: 'Проверка доказательств',
  review: 'Проверка неоднозначных сведений',
  identity: 'Сопоставление персон',
  projection: 'Подготовка результатов',
  continuation: 'Прогресс сохранён, ожидается продолжение',
  waiting: 'Ожидание доступных ресурсов',
  completed: 'Анализ завершён',
  partial: 'Часть сведений требует проверки',
  interrupted: 'Анализ прерван',
  cancelled: 'Остановлено исследователем',
};

function StopAnalysis({ job }: { job: Job }) {
  const { user } = useAuth();
  const [waiting, setWaiting] = useState(false);
  const [error, setError] = useState('');
  if (user?.role !== 'researcher') return null;
  return (
    <>
      <button
        className="text-button"
        disabled={waiting}
        onClick={async () => {
          if (!window.confirm('Остановить анализ? Уже опубликованные результаты сохранятся.'))
            return;
          setWaiting(true);
          try {
            await api.cancelSemantic(job.id);
          } catch (err) {
            setError(errorText(err));
            setWaiting(false);
          }
        }}
      >
        {waiting ? 'Остановка…' : 'Остановить анализ'}
      </button>
      {error && <ErrorBox message={error} />}
    </>
  );
}
function SemanticStatus({ job }: { job: Job }) {
  const p = job.semantic_progress;
  if (!p) return null;
  return (
    <div className="semantic-progress" role="status">
      <strong>{semanticPhases[p.phase]}</strong>
      {(job.status === 'queued' || job.status === 'running') && <StopAnalysis job={job} />}
      <p>
        Проверено фрагментов страницы {p.completed} из {p.total} · Покрыто символов {p.covered} из{' '}
        {p.chars}
      </p>
      <small>
        Кандидатов в персоны {p.candidates} · Проверено {p.checked_people} · Упоминаний {p.mentions}
      </small>
      <small>
        Проверено утверждений {p.checked_claims} · Подтверждено в окнах до объединения повторов —
        фактов {p.facts}, связей {p.links}
      </small>
      {p.final_mentions != null && (
        <small>
          После объединения на странице — упоминаний {p.final_mentions}, фактов {p.final_facts},
          связей {p.final_links}
        </small>
      )}
      <small>
        Восстановлено записей {p.restored} · Из них завершённых фрагментов {p.restored_completed} ·
        Ожидают повторной обработки {p.retry_pending}
      </small>
      <small>
        Свободно слотов по журналу {p.available} · Цикл {p.cycles} · Циклов без прогресса подряд{' '}
        {p.stalls} · Активное время {p.active_seconds_partial && 'не менее '}
        {Math.floor(p.active_seconds)} с · С первого запуска {Math.floor(p.seconds)} с
      </small>
      {p.exhausted_reason && (
        <strong>
          Для повторной обработки исчерпан лимит{' '}
          {
            {
              calls: 'запросов',
              tokens: 'токенов',
              cycles: 'циклов',
              stalls: 'циклов без прогресса',
              splits: 'разбиений',
            }[p.exhausted_reason]
          }
          .
        </strong>
      )}
      {p.reason_counts && (
        <small>
          Без доказательств {p.reason_counts.absent} · Неоднозначно {p.reason_counts.ambiguous} ·
          Противоречий {p.reason_counts.contradiction} · Не найдено персон{' '}
          {p.reason_counts.identity_absent} · Неоднозначных персон{' '}
          {p.reason_counts.identity_ambiguous}
        </small>
      )}
      {p.mass_absent > 0 && (
        <strong>
          Фрагментов без подтверждений при 10 и более утверждениях — {p.mass_absent}. Проверьте
          формат записей.
        </strong>
      )}
      {p.metrics && (
        <small>
          За цикл суммарно по узлам · Занято {p.metrics.busy_seconds.toFixed(1)} с · Ожидание заявок{' '}
          {p.metrics.wait_seconds.toFixed(1)} с · Генераций {p.metrics.generation_calls} за{' '}
          {p.metrics.generation_seconds.toFixed(1)} с · Повторных попыток генерации{' '}
          {p.metrics.retries}
        </small>
      )}
    </div>
  );
}

const processingErrors: Record<string, string> = {
  'Semantic resource limit or repeated cycles without progress':
    'Достигнут лимит ресурсов анализа или несколько циклов не дали новых результатов. Проверьте доступность моделей и бюджет задания.',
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
export function JobBadge({ job }: { job: Pick<Job, 'status'> }) {
  return <span className={'badge ' + job.status}>{status[job.status]}</span>;
}
export function CatalogueJobStatus({ job }: { job: import('../api/types').Summary['latest_job'] }) {
  if (!job) return <span className="badge neutral">Заданий пока нет</span>;
  return (
    <div>
      <JobBadge job={job} />
      <small>
        {(job.semantic_phase &&
          semanticPhases[job.semantic_phase as keyof typeof semanticPhases]) ||
          jobStage(job)}
      </small>
    </div>
  );
}
export function JobFeedback({ job }: { job: Job }) {
  const active = job.status === 'queued' || job.status === 'running';
  const lastFailure = job.attempts.filter((attempt) => attempt.status === 'failed').at(-1);
  return (
    <>
      <small>
        Попытки: {job.attempt_count} / {job.max_attempts}
      </small>
      <SemanticStatus job={job} />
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
      {job.error && job.semantic_progress?.phase !== 'cancelled' && (
        <ErrorBox message={processingError(job.error)} />
      )}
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
  if (error && !jobs) return <ErrorBox message={'Состояние обработки: ' + error} retry={refresh} />;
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
          {latest.semantic_progress
            ? semanticPhases[latest.semantic_progress.phase]
            : jobStage(latest)}
        </small>
      </div>
    );
  }
  return (
    <div className="jobs">
      {error && (
        <ErrorBox
          message={'Не удалось обновить состояние. Показаны последние доступные данные. ' + error}
          retry={refresh}
        />
      )}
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
