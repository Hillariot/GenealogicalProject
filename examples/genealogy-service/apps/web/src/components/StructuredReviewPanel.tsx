import { useCallback, useEffect, useRef, useState } from 'react';
import { api, ApiError, errorText, isAbort } from '../api/client';
import type {
  ReviewValue,
  StructuredCorrection,
  StructuredCorrectionRequest,
  StructuredPage,
} from '../api/types';
import { useAuth } from '../auth/AuthProvider';
import { useDraftGuard } from '../navigation/DraftGuard';
import {
  evidence,
  object,
  predicates,
  precisionLabels,
  unknownValue,
  valueText,
  type Evidence,
} from '../structured/evidence';
import { ErrorBox } from './common';

type Edit = {
  base: StructuredPage;
  operation: StructuredCorrectionRequest['operation'];
  target: Evidence;
  value: ReviewValue;
  predicate: NonNullable<StructuredCorrectionRequest['predicate']>;
  reason: string;
};
function SourceRefs({
  target,
  pageNumber,
  onSource,
}: {
  target: Evidence;
  pageNumber: number;
  onSource: () => void;
}) {
  return (
    <div className="evidence-source">
      {target.source_refs.map((ref, index) => (
        <details key={index}>
          <summary>Источник · страница {pageNumber}</summary>
          <p>
            {ref.source_id} · {ref.document_id} · {ref.page_id}
          </p>
          {ref.quote && <blockquote>{ref.quote}</blockquote>}
          <button className="text-button" onClick={onSource}>
            К скану и OCR страницы {pageNumber}
          </button>
        </details>
      ))}
    </div>
  );
}
export function StructuredReviewPanel({
  documentId,
  pageId,
  pageNumber,
  data,
  loading,
  onRefresh,
  onSource,
  revision,
  textVersionId,
  readOnly = false,
}: {
  documentId: string;
  pageId: string;
  pageNumber: number;
  data?: StructuredPage;
  loading: boolean;
  onRefresh: () => void;
  onSource: () => void;
  revision: number;
  textVersionId?: string;
  readOnly?: boolean;
}) {
  const [retained, setRetained] = useState<StructuredPage | undefined>(data);
  const [edit, setEdit] = useState<Edit | null>(null);
  const [history, setHistory] = useState<StructuredCorrection[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [historyError, setHistoryError] = useState('');
  const [historyBusy, setHistoryBusy] = useState(false);
  const [localRevision, setLocalRevision] = useState(0);
  const [error, setError] = useState('');
  const [conflict, setConflict] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const lock = useRef(false);
  const pending = useRef<{ key: string; id: string } | null>(null);
  const controller = useRef<AbortController | null>(null);
  const { user } = useAuth();
  const guard = useDraftGuard();
  const source = 'structured:' + documentId + ':' + pageId;
  const track = useCallback((value: boolean) => guard.track(source, value), [guard.track, source]);
  const current = data ?? retained;
  const review = current?.review;
  const writable = user?.role === 'researcher' && !readOnly;
  const initial =
    edit?.operation === 'mention_name'
      ? edit.target.name
      : edit?.operation === 'fact_value'
        ? edit.target.value
        : unknownValue;
  const dirty =
    !!edit &&
    (JSON.stringify(edit.value) !== JSON.stringify(initial) ||
      edit.reason !== '' ||
      edit.operation === 'add_fact');
  const otherDirty = guard.dirty && !dirty;
  const blocked = otherDirty || loading || !data;
  useEffect(() => {
    if (data) setRetained(data);
  }, [data]);
  useEffect(() => {
    track(dirty);
  }, [dirty, track]);
  useEffect(
    () => () => {
      track(false);
      controller.current?.abort();
    },
    [track],
  );
  const lastDiscard = useRef(guard.discardRevision);
  useEffect(() => {
    if (lastDiscard.current !== guard.discardRevision) {
      lastDiscard.current = guard.discardRevision;
      setEdit(null);
      setError('');
      setConflict(false);
    }
  }, [guard.discardRevision]);
  useEffect(() => {
    setOffset(0);
    setHistory([]);
  }, [documentId, pageId, revision, localRevision]);
  useEffect(() => {
    const request = new AbortController();
    setHistoryBusy(true);
    setHistoryError('');
    void api
      .structuredHistory(documentId, pageId, offset, request.signal)
      .then((result) => {
        if (!request.signal.aborted) {
          setHistory((value) =>
            offset
              ? [...value, ...result.items.filter((row) => !value.some((old) => old.id === row.id))]
              : result.items,
          );
          setTotal(result.total);
        }
      })
      .catch((error) => {
        if (!isAbort(error)) setHistoryError(errorText(error));
      })
      .finally(() => {
        if (!request.signal.aborted) setHistoryBusy(false);
      });
    return () => request.abort();
  }, [documentId, pageId, offset, revision, localRevision]);
  function begin(operation: Edit['operation'], target: Evidence) {
    if (!current?.review || !writable || blocked) return;
    const action = () => {
      setEdit({
        base: structuredClone(current),
        operation,
        target: structuredClone(target),
        value: structuredClone(
          operation === 'mention_name'
            ? (target.name ?? unknownValue)
            : operation === 'fact_value'
              ? (target.value ?? unknownValue)
              : unknownValue,
        ),
        predicate: 'birth_date',
        reason: '',
      });
      setError('');
      setConflict(false);
      setNotice('');
    };
    if (dirty) guard.request(action);
    else action();
  }
  function patchValue(patch: Partial<ReviewValue>) {
    setEdit((value) => (value ? { ...value, value: { ...value.value, ...patch } } : null));
  }
  async function save() {
    if (!edit?.base.review || !dirty || !writable || lock.current || blocked) return;
    const payload = {
      artifact_version_id: edit.base.artifact_version_id!,
      based_on_sha256: edit.base.review.base_sha256,
      expected_revision: edit.base.review.revision,
      operation: edit.operation,
      target_id: edit.target.id,
      predicate: edit.operation === 'add_fact' ? edit.predicate : null,
      value: edit.value,
      reason: edit.reason || null,
    };
    const key = JSON.stringify(payload);
    if (pending.current?.key !== key) pending.current = { key, id: crypto.randomUUID() };
    lock.current = true;
    setBusy(true);
    setError('');
    setConflict(false);
    controller.current = new AbortController();
    try {
      await api.correctStructured(
        documentId,
        { ...payload, correction_id: pending.current.id },
        controller.current.signal,
      );
      if (controller.current.signal.aborted) return;
      setEdit(null);
      track(false);
      setNotice('Исправление сведений сохранено. Автоматический результат и источники сохранены.');
      setOffset(0);
      setLocalRevision((value) => value + 1);
      onRefresh();
    } catch (error) {
      if (!isAbort(error)) {
        setError(
          error instanceof ApiError && error.status === 422
            ? 'Проверьте значение, точность и границы диапазона.'
            : errorText(error),
        );
        setConflict(error instanceof ApiError && error.status === 409);
      }
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  const mentions = evidence(review?.effective_mentions ?? current?.mentions ?? []);
  const facts = evidence(review?.effective_facts ?? current?.facts ?? []);
  const originals = evidence(current?.facts ?? []);
  const originalMentions = evidence(current?.mentions ?? []);
  function factRow(fact: Evidence) {
    const automatic = originals.find((item) => item.id === fact.id);
    const manual = !!review?.field_corrections?.['fact:' + fact.id];
    return (
      <li key={fact.id} className="fact-row">
        <div>
          <strong>{predicates[fact.predicate || ''] || fact.predicate}</strong>
          <span className="fact-value">{valueText(fact.value)}</span>
          {fact.value?.precision !== 'unknown' && (
            <small>{precisionLabels[fact.value?.precision ?? 'unknown']}</small>
          )}
          {fact.value?.original && <small>Историческая формулировка: {fact.value.original}</small>}
          <span className={'badge ' + (manual ? 'completed' : 'neutral')}>
            {manual ? 'Ручное исправление' : 'Автоматическое извлечение'}
          </span>
          {manual && automatic && (
            <div className="alternative-value">
              Автоматическое значение: <span>{valueText(automatic.value)}</span>
              <small>Исходный вариант остаётся в истории и не перезаписывается.</small>
            </div>
          )}
          <SourceRefs target={fact} pageNumber={pageNumber} onSource={onSource} />
        </div>
        {writable && (
          <button
            className="text-button"
            disabled={blocked || busy}
            onClick={() => begin('fact_value', fact)}
          >
            Исправить {predicates[fact.predicate || ''] || fact.predicate}
          </button>
        )}
      </li>
    );
  }
  return (
    <section className="panel structured-panel" aria-label="Люди и факты страницы">
      <div className="section-title">
        <div>
          <p className="eyebrow">ПРОВЕРКА СВЕДЕНИЙ</p>
          <h2>Люди и факты · страница {pageNumber}</h2>
        </div>
        <button
          className="text-button"
          onClick={() => {
            setLocalRevision((value) => value + 1);
            onRefresh();
          }}
        >
          Обновить сведения
        </button>
      </div>
      <p className="muted">
        Это упоминания в историческом источнике. Личности не объединяются автоматически.
      </p>
      {loading && (
        <p role="status" className="muted">
          Обновляем сведения с сервера. Актуальность прежнего ответа ещё не подтверждена.
        </p>
      )}
      {!data && !loading && retained && (
        <p className="warning">
          Показан прежний ответ сервера. Актуальность сведений не подтверждена.
        </p>
      )}
      {textVersionId && current?.input_version_id !== textVersionId && (
        <p className="warning">Сведения относятся к другой сохранённой версии текста.</p>
      )}
      {current?.status === 'stale' && (
        <p className="warning">
          Извлечение получено из устаревшего текста. Для нового текста запустите повторное
          извлечение выше.
        </p>
      )}
      {review?.needs_recalculation && (
        <p className="warning" role="status">
          Есть ручные исправления. Зависимые предположения требуют пересмотра; сопоставления
          отмечены неактуальными. Родственные связи не пересчитывались.
        </p>
      )}
      {!!review?.previous_correction_count && (
        <p className="warning">
          Есть исправления прежнего извлечения: {review.previous_correction_count}. Они доступны в
          истории и не переносятся на новое извлечение автоматически.
        </p>
      )}
      {otherDirty && (
        <p className="warning">
          Сначала сохраните или отмените правку OCR, затем редактируйте сведения.
        </p>
      )}
      {!mentions.length && (
        <p className="empty-evidence">
          {current?.status === 'not_extracted'
            ? 'Сведения ещё не извлечены.'
            : 'В этом результате нет выявленных людей. Данные не выдумываются.'}
        </p>
      )}
      {mentions.map((mention) => {
        const manual = !!review?.field_corrections?.['mention:' + mention.id];
        const automatic = originalMentions.find((item) => item.id === mention.id);
        const ownFacts = facts.filter((fact) => fact.subject_id === mention.id);
        return (
          <article className="mention-card" key={mention.id}>
            <div className="section-title">
              <h3>
                ФИО: <span>{valueText(mention.name)}</span>
              </h3>
              {writable && (
                <button
                  className="text-button"
                  disabled={blocked || busy || !review}
                  onClick={() => begin('mention_name', mention)}
                >
                  Исправить ФИО
                </button>
              )}
            </div>
            <small className="muted">
              ФИО сохраняется в исходном порядке без автоматического разделения на фамилию, имя и
              отчество.
            </small>
            <span className={'badge ' + (manual ? 'completed' : 'neutral')}>
              {manual ? 'Ручное исправление' : 'Автоматическое извлечение'}
            </span>
            {manual && automatic && (
              <p className="alternative-value">Автоматическое ФИО: {valueText(automatic.name)}</p>
            )}
            <SourceRefs target={mention} pageNumber={pageNumber} onSource={onSource} />
            <dl className="missing-fields">
              {['sex', 'birth_date', 'birth_place', 'death_date', 'death_place']
                .filter((predicate) => !ownFacts.some((fact) => fact.predicate === predicate))
                .map((predicate) => (
                  <div key={predicate}>
                    <dt>{predicates[predicate]}</dt>
                    <dd aria-label={predicates[predicate] + ': значение отсутствует'}></dd>
                  </div>
                ))}
            </dl>
            <ul className="fact-list">{ownFacts.map(factRow)}</ul>
            {writable && (
              <button
                className="text-button"
                disabled={blocked || busy || !review}
                onClick={() => begin('add_fact', mention)}
              >
                Добавить факт или альтернативное значение
              </button>
            )}
          </article>
        );
      })}
      {facts.some((fact) => !mentions.some((mention) => mention.id === fact.subject_id)) && (
        <section>
          <h3>Другие факты источника</h3>
          <ul className="fact-list">
            {facts
              .filter((fact) => !mentions.some((mention) => mention.id === fact.subject_id))
              .map(factRow)}
          </ul>
        </section>
      )}
      {edit && (
        <form
          className="structured-form"
          aria-label="Исправление сведений"
          onSubmit={(event) => {
            event.preventDefault();
            void save();
          }}
        >
          <h3>
            {edit.operation === 'mention_name'
              ? 'Исправление ФИО'
              : edit.operation === 'add_fact'
                ? 'Новый факт с прежней ссылкой на источник'
                : 'Исправление одного факта'}
          </h3>
          <p className="muted">
            Изменение создаёт новую версию. Идентификаторы и ссылки на исторический источник не
            редактируются.
          </p>
          {edit.base.review?.revision !== review?.revision && (
            <p className="warning">
              Сведения на сервере изменились. Черновик сохранён; база правки не была заменена.
            </p>
          )}
          <fieldset disabled={busy || blocked || !writable}>
            {edit.operation === 'add_fact' && (
              <label>
                Вид факта
                <select
                  value={edit.predicate}
                  onChange={(event) => {
                    const predicate = event.target.value as Edit['predicate'];
                    setEdit((value) => (value ? { ...value, predicate } : null));
                  }}
                >
                  {Object.entries(predicates).map(([key, label]) => (
                    <option key={key} value={key}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <div className="form-grid">
              <label>
                Точность
                <select
                  value={edit.value.precision}
                  onChange={(event) => {
                    const precision = event.target.value as ReviewValue['precision'];
                    patchValue({
                      precision,
                      ...(precision === 'unknown'
                        ? { value: null, earliest: null, latest: null }
                        : {}),
                    });
                  }}
                >
                  {Object.entries(precisionLabels).map(([key, label]) => (
                    <option key={key} value={key}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Значение
                <input
                  aria-label="Исправленное значение"
                  maxLength={4000}
                  disabled={edit.value.precision === 'unknown'}
                  value={edit.value.value ?? ''}
                  required={['exact', 'approximate'].includes(edit.value.precision)}
                  onChange={(event) => patchValue({ value: event.target.value || null })}
                />
              </label>
              {edit.value.precision === 'range' && (
                <>
                  <label>
                    Ранняя граница
                    <input
                      maxLength={4000}
                      required
                      value={edit.value.earliest ?? ''}
                      onChange={(event) => patchValue({ earliest: event.target.value || null })}
                    />
                  </label>
                  <label>
                    Поздняя граница
                    <input
                      maxLength={4000}
                      required
                      value={edit.value.latest ?? ''}
                      onChange={(event) => patchValue({ latest: event.target.value || null })}
                    />
                  </label>
                </>
              )}
              <label className="wide">
                Историческая формулировка
                <input
                  maxLength={4000}
                  value={edit.value.original ?? ''}
                  onChange={(event) => patchValue({ original: event.target.value || null })}
                />
              </label>
              <label className="wide">
                Основание исправления
                <textarea
                  maxLength={4000}
                  value={edit.reason}
                  onChange={(event) => {
                    const reason = event.target.value;
                    setEdit((value) => (value ? { ...value, reason } : null));
                  }}
                />
              </label>
            </div>
          </fieldset>
          {error && <ErrorBox message={error} />}
          {conflict && (
            <div className="warning" role="status">
              <strong>Конфликт версии. Введённые сведения остались в форме.</strong>
              <p>
                Можно загрузить актуальные данные без замены черновика. Для переноса правки откройте
                новую форму после явного отказа от текущей.
              </p>
              <button
                type="button"
                onClick={() => {
                  setLocalRevision((value) => value + 1);
                  onRefresh();
                }}
              >
                Обновить актуальные сведения, сохранив черновик
              </button>
            </div>
          )}
          <div className="form-footer">
            <button
              type="button"
              onClick={() => {
                if (dirty) guard.request(() => setEdit(null));
                else setEdit(null);
              }}
            >
              Отменить правку
            </button>
            <button
              className="primary"
              disabled={busy || !dirty || blocked || !writable}
              type="submit"
            >
              {busy ? 'Сохраняем сведения…' : 'Сохранить исправление сведений'}
            </button>
          </div>
        </form>
      )}
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}
      <details className="structured-history">
        <summary>История ручных исправлений · {total}</summary>
        {historyError && (
          <ErrorBox message={historyError} retry={() => setLocalRevision((value) => value + 1)} />
        )}
        {history.map((item) => (
          <article key={item.id}>
            <span className={'badge ' + (item.active ? 'completed' : 'neutral')}>
              {item.active ? 'Текущее извлечение' : 'Прежнее извлечение'}
            </span>
            <p>
              {item.operation === 'mention_name'
                ? 'ФИО'
                : predicates[item.predicate || ''] || item.predicate}
              : <strong>{valueText(item.value)}</strong>
            </p>
            <small>
              Автор: {item.author_id} ·{' '}
              {new Intl.DateTimeFormat('ru-RU', { dateStyle: 'medium', timeStyle: 'short' }).format(
                new Date(item.created_at),
              )}{' '}
              · {item.id}
            </small>
            <p>Предыдущий вариант: {valueText(item.previous_value)}</p>
            {item.reason && <p>Основание: {item.reason}</p>}
            {item.source_refs.map((ref, index) => (
              <blockquote key={index}>{String(object(ref).quote ?? '')}</blockquote>
            ))}
          </article>
        ))}
        {historyBusy && <p role="status">Загружаем историю исправлений…</p>}
        {!historyBusy && !total && !historyError && <p>Ручных исправлений пока нет.</p>}
        {history.length < total && (
          <button disabled={historyBusy} onClick={() => setOffset(history.length)}>
            Ещё исправления
          </button>
        )}
      </details>
      <p className="footnote">
        Исходный документ, OCR и автоматические извлечения остаются в истории. Ручная версия не
        означает пересчёта родственных связей.
      </p>
    </section>
  );
}
