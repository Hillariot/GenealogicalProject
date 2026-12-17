import { useEffect, useRef, useState } from 'react';
import { Link, useParams, useSearchParams, useLocation } from 'react-router-dom';
import { api, ApiError, errorText, isAbort } from '../api/client';
import type { Relation, RelationHistory } from '../api/types';
import { useAuth } from '../auth/AuthProvider';
import { ErrorBox } from '../components/common';
import { RelationshipSources } from '../components/RelationshipSources';
import { ManualRelationshipForm } from '../components/ManualRelationshipForm';
import { object, uncertain, valueText, precisionLabels } from '../structured/evidence';

import {
  relationTypes,
  relationStatuses as statuses,
  participantLabel as label,
  participantTitles,
  hasContradictions,
} from '../relationships/presentation';
import { RelationshipFilters } from '../relationships/RelationshipFilters';
import { RelationshipEmpty } from '../relationships/RelationshipEmpty';
import { Pagination } from '../persons/PersonResult';
import { personName } from '../persons/catalogue';
import { useRequest } from '../persons/useRequest';
export { relationTypes } from '../relationships/presentation';

function EndpointName({ id }: { id: string }) {
  const { data, error, loading, retry } = useRequest(id, (signal) => api.mention(id, signal));
  return (
    <>
      <Link to={'/mentions/' + encodeURIComponent(id)}>
        {data ? personName(data) : loading ? 'Загружаем имя…' : 'Открыть участника'}
      </Link>
      {error && (
        <button type="button" className="text-button" onClick={retry}>
          Повторить загрузку имени
        </button>
      )}
    </>
  );
}
function RelationParticipants({ row }: { row: Relation }) {
  const titles = participantTitles(row.type);
  return (
    <div className="relationship-participants">
      {(['source', 'target'] as const).map((end, index) => {
        const person = object(row.result[end === 'source' ? 'subject' : 'object']);
        const id = row[end === 'source' ? 'source_endpoint' : 'target_endpoint'];
        return (
          <div key={end}>
            <span className="muted">{titles[index]}</span>
            <strong>
              {label(row, end) === 'Имя не указано' ? (
                <EndpointName id={id} />
              ) : (
                <Link to={'/mentions/' + encodeURIComponent(id)}>{label(row, end)}</Link>
              )}
            </strong>
            <small>
              {person.kind === 'confirmed_identity'
                ? 'Упоминание установленной личности'
                : 'Упоминание в документе'}
            </small>
          </div>
        );
      })}
    </div>
  );
}
function relationshipSummary(value: unknown) {
  const spec = object(value);
  const type = relationTypes[spec.kind as keyof typeof relationTypes] || 'Вид не указан';
  const when = uncertain(spec.date);
  const qualifiers = [
    spec.kind === 'parent'
      ? spec.parentage === 'biological'
        ? 'биологическое родительство'
        : 'биологическое происхождение не установлено'
      : '',
    spec.kind === 'adoptive_parent'
      ? spec.adoption_basis === 'explicit_adoption'
        ? 'явное усыновление'
        : spec.adoption_basis === 'foster_term'
          ? 'термин «приёмный», юридическое основание не установлено'
          : 'основание не уточнено'
      : '',
    valueText(when) ? precisionLabels[when.precision] + ': ' + valueText(when) : '',
  ].filter(Boolean);
  return [type, ...qualifiers].join(' · ');
}
function Explanation({ row }: { row: Relation }) {
  const factors = Array.isArray(row.result.factors) ? row.result.factors.map(object) : [];
  const missing = Array.isArray(row.result.missing_information)
    ? row.result.missing_information
    : [];
  return (
    <details>
      <summary>Основания, альтернативы и противоречия</summary>
      {factors.map((factor, index) => (
        <section key={index}>
          <p>
            {String(factor.description || factor.code || '')} · вклад в оценку:{' '}
            {Number(factor.weight) > 0 ? '+' : ''}
            {String(factor.weight ?? 'не указан')}
          </p>
          {factor.values != null && (
            <details>
              <summary>Исходные значения и альтернативы</summary>
              <pre className="source-text">{JSON.stringify(factor.values, null, 2)}</pre>
            </details>
          )}
        </section>
      ))}
      {(['positives', 'negatives', 'explanations'] as const).map(
        (key) =>
          Array.isArray(row.result[key]) &&
          row.result[key].length > 0 && (
            <section key={key}>
              <h3>
                {key === 'positives'
                  ? 'Поддерживающие сведения'
                  : key === 'negatives'
                    ? 'Противоречия и ограничения'
                    : 'Пояснения'}
              </h3>
              <ul>
                {row.result[key].map((value: unknown, index: number) => (
                  <li key={index}>{String(value)}</li>
                ))}
              </ul>
            </section>
          ),
      )}
      {missing.map((value, index) => (
        <p className="warning" key={index}>
          {String(value)}
        </p>
      ))}
      {row.evidence.map((item, index) => (
        <section key={index}>
          <p>
            {item.evidence_type === 'indirect' ? 'Косвенное основание' : 'Прямое указание'}
            {item.contradictory ? ' · Противоречие' : ''}
            {item.uncertain ? ' · Неопределённость' : ''}
          </p>
          {Array.isArray(item.explanations) &&
            item.explanations.map((value, index) => <p key={index}>{String(value)}</p>)}
          {Array.isArray(item.unresolved_reasons) &&
            item.unresolved_reasons.map((value, index) => (
              <p className="warning" key={index}>
                {String(value)}
              </p>
            ))}
        </section>
      ))}
      {!factors.length && !row.evidence.length && (
        <p>Автоматических оснований нет. Проверьте приложенные источники или ручное утверждение.</p>
      )}
    </details>
  );
}
export function RelationState({ row }: { row: Relation }) {
  return (
    <div className="relation-state">
      <strong
        className={
          'badge ' +
          (row.status === 'confirmed'
            ? 'completed'
            : row.status === 'rejected'
              ? 'neutral'
              : 'queued')
        }
      >
        {statuses[row.status]}
      </strong>
      {hasContradictions(row) && (
        <span className="badge failed">Есть противоречия — проверьте основания</span>
      )}
      {Array.isArray(row.result.warnings) && row.result.warnings.length > 0 && (
        <span className="badge queued">Есть замечания к связи</span>
      )}
      <span>
        {row.freshness === 'stale' ? 'Исходные данные устарели' : 'Исходные данные актуальны'}
      </span>
      {row.reviewed_evidence_current === false && (
        <span className="warning">Доказательства проверенной ревизии устарели</span>
      )}
      <span>
        {row.origin === 'manual' ? 'Добавлено исследователем' : 'Автоматическое предложение'} ·{' '}
        {row.confidence_percent == null
          ? 'Оценка алгоритма отсутствует'
          : 'Оценка алгоритма: ' + row.confidence_percent + '%'}
      </span>
    </div>
  );
}
export function Relationships() {
  const [params, setParams] = useSearchParams();
  const [reload, setReload] = useState(0);
  const { hash } = useLocation();
  const [openManual, setOpenManual] = useState(hash === '#manual-relationship' ? 1 : 0);
  useEffect(() => {
    if (hash === '#manual-relationship') setOpenManual((value) => value + 1);
  }, [hash]);
  const [analyzing, setAnalyzing] = useState(false);
  const [analysisError, setAnalysisError] = useState('');
  const analysisLock = useRef(false);
  const analysisRequest = useRef<AbortController | null>(null);
  useEffect(() => () => analysisRequest.current?.abort(), []);
  const { user } = useAuth();
  const raw = Number(params.get('offset'));
  const offset =
    Number.isSafeInteger(raw) && raw >= 0 && raw <= 10000 ? Math.floor(raw / 20) * 20 : 0;
  const query = new URLSearchParams(params);
  query.set('limit', '20');
  query.set('offset', String(offset));
  query.set(
    'include_rejected',
    params.get('status') === 'rejected' || params.get('include_rejected') === 'true'
      ? 'true'
      : 'false',
  );
  const key = query.toString();
  const { data, error, loading, retry } = useRequest(key + ':' + reload, (signal) =>
    api.relationships(new URLSearchParams(key), signal),
  );
  function filter(name: string, value: string) {
    const next = new URLSearchParams(params);
    if (name === 'status') {
      next.delete('include_rejected');
      if (value === 'all') {
        next.set('include_rejected', 'true');
        value = '';
      }
    }
    if (value) next.set(name, value);
    else next.delete(name);
    next.delete('offset');
    setParams(next, { replace: true });
  }
  function page(value: number) {
    const next = new URLSearchParams(params);
    next.set('offset', String(value));
    setParams(next);
  }
  const filtered =
    [
      'q',
      'participant_id',
      'type',
      'status',
      'document_id',
      'source_id',
      'period_from',
      'period_to',
    ].some((key) => !!params.get(key)) || Number(params.get('min_confidence')) > 0;
  const add = user?.role === 'researcher' ? () => setOpenManual((value) => value + 1) : undefined;
  return (
    <>
      <header className="page-heading">
        <div>
          <p className="eyebrow">ПРОВЕРКА ИСТОЧНИКОВ</p>
          <h1>Родственные связи</h1>
          <p>
            Найдите отношения между людьми, проверьте основания и решение исследователя. Отдельные
            упоминания сохраняют связь с документами.
          </p>
        </div>
        {add && (
          <button className="primary" onClick={add}>
            Добавить связь
          </button>
        )}
      </header>
      <RelationshipFilters
        params={params}
        change={filter}
        reset={() => setParams({})}
        threshold={data?.publication_threshold}
      />
      {user?.role === 'researcher' && !!params.get('document_id') && (
        <button
          disabled={analyzing}
          onClick={async () => {
            if (analysisLock.current) return;
            analysisLock.current = true;
            setAnalyzing(true);
            setAnalysisError('');
            analysisRequest.current = new AbortController();
            try {
              await api.inferRelations(params.get('document_id')!, analysisRequest.current.signal);
              setReload((value) => value + 1);
            } catch (error) {
              if (!isAbort(error)) setAnalysisError(errorText(error));
            } finally {
              analysisLock.current = false;
              if (!analysisRequest.current.signal.aborted) setAnalyzing(false);
            }
          }}
        >
          Повторить анализ документа
        </button>
      )}
      {analysisError && <ErrorBox message={analysisError} />}
      {error && <ErrorBox message={error} retry={retry} />}
      {loading && <p role="status">Загружаем связи…</p>}
      {data && (
        <section aria-label="Список связей">
          <p role="status">Найдено: {data.total}</p>
          <p className="muted">
            Оценка алгоритма в процентах помогает определить, что проверить в первую очередь. Это не
            гарантированная вероятность и не подтверждение связи исследователем.
          </p>
          {data.items.map((row) => (
            <article className={'panel relation-card relationship-card ' + row.status} key={row.id}>
              <h2>
                <Link to={'/relationships/' + encodeURIComponent(row.id)}>
                  {relationTypes[row.type]}
                </Link>
              </h2>
              <RelationParticipants row={row} />
              <RelationState row={row} />
              <div className="relation-actions">
                <Link to={'/relationships/' + encodeURIComponent(row.id)}>
                  Основания, источники и проверка связи
                </Link>
              </div>
              <details className="relationship-card-sources">
                <summary>Источники связи</summary>
                <RelationshipSources refs={row.source_refs} />
              </details>
            </article>
          ))}
          {!data.items.length && (
            <RelationshipEmpty
              filtered={filtered}
              offset={offset}
              reset={() => setParams({})}
              firstPage={() => page(0)}
              showHidden={() =>
                setParams({
                  include_low_confidence: 'true',
                  include_stale: 'true',
                  include_rejected: 'true',
                })
              }
              add={add}
            />
          )}
          <Pagination
            offset={offset}
            total={data.total}
            count={data.items.length}
            loading={loading}
            maximum={10000}
            onPage={page}
          />
        </section>
      )}
      {user?.role === 'researcher' ? (
        <ManualRelationshipForm
          openRequest={openManual}
          onSaved={() => setReload((value) => value + 1)}
        />
      ) : (
        <p>Режим просмотра: добавлять и проверять связи может исследователь.</p>
      )}
    </>
  );
}
export function RelationshipDetail() {
  const { id = '' } = useParams();
  const { user } = useAuth();
  const [row, setRow] = useState<Relation | null>(null);
  const [history, setHistory] = useState<RelationHistory | null>(null);
  const [historyOffset, setHistoryOffset] = useState(0);
  const [showHistory, setShowHistory] = useState(false);
  const [error, setError] = useState('');
  const [historyError, setHistoryError] = useState('');
  const [notice, setNotice] = useState('');
  const [conflict, setConflict] = useState(false);
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);
  const [historyReload, setHistoryReload] = useState(0);
  const [reason, setReason] = useState('');
  const lock = useRef(false);
  const pending = useRef<{ content: string; id: string } | null>(null);
  const request = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    setRow(null);
    setError('');
    setConflict(false);
    setNotice('');
    void api
      .relationship(id, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) setRow(value);
      })
      .catch((error) => {
        if (!isAbort(error)) setError(errorText(error));
      });
    return () => {
      controller.abort();
      request.current?.abort();
    };
  }, [id, reload]);
  useEffect(() => {
    if (!showHistory) return;
    const controller = new AbortController();
    setHistoryError('');
    setHistory(null);
    void api
      .relationHistory(id, historyOffset, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) setHistory(value);
      })
      .catch((error) => {
        if (!isAbort(error)) setHistoryError(errorText(error));
      });
    return () => controller.abort();
  }, [id, showHistory, historyOffset, reload, historyReload]);
  async function decide(action: 'confirm' | 'reject') {
    if (!row || user?.role !== 'researcher' || lock.current || conflict || !row.current) return;
    lock.current = true;
    setBusy(true);
    setError('');
    setNotice('');
    request.current = new AbortController();
    const body = {
      revision_id: row.revision_id,
      expected_decision_version: row.decision_version,
      action,
      reason: reason || null,
    };
    const content = JSON.stringify([id, body]);
    if (pending.current?.content !== content)
      pending.current = { content, id: crypto.randomUUID() };
    let saved = false;
    try {
      await api.decideRelation(
        id,
        { ...body, request_id: pending.current.id },
        request.current.signal,
      );
      saved = true;
      // Receipt success is followed by authoritative detail/history, never a local status guess.
      const fresh = await api.relationship(id, request.current.signal);
      setRow(fresh);
      setHistoryReload((value) => value + 1);
      setNotice('Решение сохранено.');
      pending.current = null;
    } catch (error) {
      if (!isAbort(error)) {
        if (saved) {
          setConflict(true);
          setError('Решение сохранено, но повторное получение связи не удалось. Обновите данные.');
        } else if (error instanceof ApiError && error.status === 409) {
          setConflict(true);
          setError(
            'Связь или доказательства изменились. Обновите данные и проверьте актуальную ревизию перед новым решением.',
          );
        } else setError(errorText(error));
      }
    } finally {
      lock.current = false;
      if (!request.current.signal.aborted) setBusy(false);
    }
  }
  return (
    <>
      <Link className="back-link" to="/relationships">
        ← Родственные связи
      </Link>
      {error && <ErrorBox message={error} />}
      {conflict && (
        <button
          onClick={() => {
            setBusy(false);
            setReload(reload + 1);
          }}
        >
          Обновить данные
        </button>
      )}
      {row ? (
        <>
          <section className="panel relation-card">
            <h1>{relationTypes[row.type]}</h1>
            <RelationParticipants row={row} />
            <RelationState row={row} />
            <p className="muted">
              Оценка алгоритма помогает выбрать, что проверить. Высокая оценка не заменяет
              подтверждение исследователем.
            </p>
            <details className="relationship-technical">
              <summary>Версии и служебные сведения</summary>
              <p>
                Последняя ревизия: {row.revision_id} (№{row.revision}). Проверена:{' '}
                {row.reviewed_revision_id || 'ещё не проверена'}.
              </p>
            </details>
            {row.reviewed_revision_id && row.reviewed_revision_id !== row.revision_id && (
              <p className="warning">
                Новый результат алгоритма ещё не проверен. Решение относится к другой ревизии.
              </p>
            )}
            <p>Сведения по текущему решению: {relationshipSummary(row.relationship)}</p>
            {row.reviewed_revision_id !== row.revision_id && (
              <p>
                Последний автоматический результат: {relationshipSummary(row.result.relationship)}
              </p>
            )}
            {!!row.result.assertion && (
              <p>
                Утверждение: {String(row.result.assertion)}. {String(row.result.comment || '')}
              </p>
            )}
            <Explanation row={row} />
            <details className="relationship-technical">
              <summary>Сведения об алгоритме</summary>
              <small>
                Алгоритм/конфигурация: {row.config_version} · входы: {row.input_fingerprint}
              </small>
            </details>
          </section>
          {user?.role === 'researcher' ? (
            <section className="panel relation-card">
              <h2>Решение исследователя</h2>
              <label>
                Основание решения
                <textarea
                  maxLength={4000}
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                />
              </label>
              <div className="relation-actions">
                <button
                  className="primary"
                  disabled={busy || conflict || !row.current}
                  onClick={() => void decide('confirm')}
                >
                  Подтвердить связь
                </button>
                <button
                  disabled={busy || conflict || !row.current}
                  onClick={() => void decide('reject')}
                >
                  Отклонить связь
                </button>
              </div>
              {!row.current && (
                <p className="warning">
                  Перед решением требуется повторный анализ актуальных исходных данных.
                </p>
              )}
            </section>
          ) : (
            <p>Режим просмотра: добавлять и проверять связи может исследователь.</p>
          )}
          {notice && <p role="status">{notice}</p>}
          <section className="panel relation-card">
            <h2>Источники последней версии</h2>
            <RelationshipSources refs={row.source_refs} />
          </section>
          {!!row.reviewed_revision_id && (
            <section className="panel relation-card">
              <h2>Источники проверенной версии</h2>
              <RelationshipSources refs={row.reviewed_source_refs} />
            </section>
          )}
          <button onClick={() => setShowHistory(!showHistory)}>
            {showHistory ? 'Скрыть историю' : 'История решений и ревизий'}
          </button>
          {showHistory && (
            <section className="panel relation-card">
              <h2>История решений и ревизий</h2>
              {historyError && (
                <ErrorBox
                  message={historyError}
                  retry={() => setHistoryReload(historyReload + 1)}
                />
              )}
              {history && (
                <>
                  <p>
                    Ревизий: {history.revision_total}; решений: {history.decision_total}
                  </p>
                  {history.decisions.map((decision) => (
                    <p key={String(decision.id)}>
                      Решение №{String(decision.decision_version)}:{' '}
                      {decision.action === 'confirm' ? 'Подтверждено' : 'Отклонено'} ·{' '}
                      {String(decision.reviewer_id)} · {String(decision.created_at)} · ревизия{' '}
                      {String(decision.revision_id)} · {String(decision.reason || '')}
                    </p>
                  ))}
                  {history.revisions.map((revision) => (
                    <details key={String(revision.id)}>
                      <summary>
                        Ревизия {String(revision.revision)} · {String(revision.id)} ·{' '}
                        {revision.current ? 'актуальна' : 'устарела'}
                      </summary>
                      <pre className="source-text">{JSON.stringify(revision.result, null, 2)}</pre>
                    </details>
                  ))}
                  <button
                    disabled={!historyOffset}
                    onClick={() => setHistoryOffset(Math.max(0, historyOffset - 20))}
                  >
                    Предыдущая история
                  </button>
                  <button
                    disabled={
                      historyOffset + 20 >= Math.max(history.revision_total, history.decision_total)
                    }
                    onClick={() => setHistoryOffset(historyOffset + 20)}
                  >
                    Следующая история
                  </button>
                </>
              )}
            </section>
          )}
        </>
      ) : (
        !error && <p role="status">Загружаем связь…</p>
      )}
    </>
  );
}
export { MentionPage } from './Mention';
