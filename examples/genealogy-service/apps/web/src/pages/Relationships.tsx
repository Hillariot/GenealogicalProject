import { useEffect, useRef, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { api, ApiError, errorText, isAbort } from '../api/client';
import type { Relation, RelationList, RelationHistory, MentionCard } from '../api/types';
import { useAuth } from '../auth/AuthProvider';
import { ErrorBox } from '../components/common';
import { RelationshipSources } from '../components/RelationshipSources';
import { ManualRelationshipForm } from '../components/ManualRelationshipForm';
import { object, uncertain, valueText, precisionLabels } from '../structured/evidence';

export const relationTypes = {
  parent: 'Родитель → ребёнок',
  adoptive_parent: 'Приёмный родитель → ребёнок',
  spouse: 'Супруги',
  sibling: 'Братья / сёстры',
};
const statuses = {
  proposed: 'Предположение — требует проверки',
  confirmed: 'Подтверждено исследователем',
  rejected: 'Отклонено — не действующее родство',
};
function label(row: Relation, end: 'source' | 'target') {
  return String(
    object(row.result[end === 'source' ? 'subject' : 'object']).label ||
      row[end === 'source' ? 'source_endpoint' : 'target_endpoint'],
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
      <strong>{statuses[row.status]}</strong>
      <span>
        {row.freshness === 'stale' ? 'Исходные данные устарели' : 'Исходные данные актуальны'}
      </span>
      {row.reviewed_evidence_current === false && (
        <span className="warning">Доказательства проверенной ревизии устарели</span>
      )}
      <span>
        {row.origin === 'manual' ? 'Ручное отношение' : 'Автоматическое предложение'} ·{' '}
        {row.confidence_percent == null
          ? 'Оценка алгоритма отсутствует'
          : 'Оценка алгоритма: ' + row.confidence_percent + '%'}
      </span>
    </div>
  );
}
export function Relationships() {
  const [params, setParams] = useSearchParams();
  const lowFromUrl = params.get('include_low_confidence') === 'true';
  const staleFromUrl = params.get('include_stale') === 'true';
  const [showLow, setShowLow] = useState(lowFromUrl);
  const [showStale, setShowStale] = useState(staleFromUrl);
  // Update controls synchronously; Router navigation may commit in a transition.
  useEffect(() => setShowLow(lowFromUrl), [lowFromUrl]);
  useEffect(() => setShowStale(staleFromUrl), [staleFromUrl]);
  const [data, setData] = useState<RelationList | null>(null);
  const [error, setError] = useState('');
  const [reload, setReload] = useState(0);
  const [analyzing, setAnalyzing] = useState(false);
  const analysisLock = useRef(false);
  const analysisRequest = useRef<AbortController | null>(null);
  useEffect(() => () => analysisRequest.current?.abort(), []);
  const { user } = useAuth();
  const offset = Math.min(10000, Math.max(0, Number(params.get('offset')) || 0));
  const query = new URLSearchParams(params);
  query.set('limit', '20');
  query.set('offset', String(offset));
  query.set('include_rejected', params.get('status') === 'rejected' ? 'true' : 'false');
  const key = query.toString();
  useEffect(() => {
    const controller = new AbortController();
    setData(null);
    setError('');
    void api
      .relationships(new URLSearchParams(key), controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) setData(value);
      })
      .catch((error) => {
        if (!isAbort(error)) setError(errorText(error));
      });
    return () => controller.abort();
  }, [key, reload]);
  function filter(name: string, value: string) {
    const next = new URLSearchParams(params);
    if (value) next.set(name, value);
    else next.delete(name);
    next.delete('offset');
    setParams(next, { replace: true });
  }
  return (
    <>
      <header className="page-heading">
        <div>
          <p className="eyebrow">ПРОВЕРКА ИСТОЧНИКОВ</p>
          <h1>Родственные связи</h1>
          <p>
            Связи между упоминаниями в документах. Упоминания ещё не объединены в реестр персон.
          </p>
        </div>
      </header>
      {user?.role === 'researcher' && !!params.get('document_id') && (
        <button
          disabled={analyzing}
          onClick={async () => {
            if (analysisLock.current) return;
            analysisLock.current = true;
            setAnalyzing(true);
            setError('');
            analysisRequest.current = new AbortController();
            try {
              await api.inferRelations(params.get('document_id')!, analysisRequest.current.signal);
              setReload((value) => value + 1);
            } catch (error) {
              if (!isAbort(error)) setError(errorText(error));
            } finally {
              analysisLock.current = false;
              if (!analysisRequest.current.signal.aborted) setAnalyzing(false);
            }
          }}
        >
          Повторить анализ документа
        </button>
      )}
      <section className="panel relation-filters" aria-label="Фильтры связей">
        <label>
          Поиск по имени, цитате или ID
          <input
            value={params.get('q') || ''}
            maxLength={200}
            onChange={(e) => filter('q', e.target.value)}
          />
        </label>
        <label>
          ID участника (упоминание)
          <input
            value={params.get('participant_id') || ''}
            onChange={(e) => filter('participant_id', e.target.value)}
          />
        </label>
        <label>
          Тип отношения
          <select value={params.get('type') || ''} onChange={(e) => filter('type', e.target.value)}>
            <option value="">Все типы</option>
            {Object.entries(relationTypes).map(([key, title]) => (
              <option key={key} value={key}>
                {title}
              </option>
            ))}
          </select>
        </label>
        <label>
          Статус
          <select
            value={params.get('status') || ''}
            onChange={(e) => filter('status', e.target.value)}
          >
            <option value="">Действующие и предложенные</option>
            {Object.entries(statuses).map(([key, title]) => (
              <option key={key} value={key}>
                {title}
              </option>
            ))}
          </select>
        </label>
        <label>
          Сортировка
          <select
            value={params.get('sort') || 'id'}
            onChange={(e) => filter('sort', e.target.value)}
          >
            <option value="id">По ID</option>
            <option value="confidence_desc">Сначала высокая оценка</option>
            <option value="confidence_asc">Сначала низкая оценка</option>
            <option value="newest">Новые ревизии</option>
          </select>
        </label>
        <label className="checkbox-row">
          <input
            type="checkbox"
            checked={showLow}
            onChange={(e) => {
              setShowLow(e.target.checked);
              filter('include_low_confidence', e.target.checked ? 'true' : '');
            }}
          />
          Показать предположения
        </label>
        <label className="checkbox-row">
          <input
            type="checkbox"
            checked={showStale}
            onChange={(e) => {
              setShowStale(e.target.checked);
              filter('include_stale', e.target.checked ? 'true' : '');
            }}
          />
          Показать устаревшие предложения
        </label>
        <p className="muted">
          Слабые неподтверждённые предложения{' '}
          {data ? 'ниже ' + data.publication_threshold + '%' : ''} скрыты по умолчанию.
          Подтверждённые связи остаются видимыми. Оценка — эвристика, а не гарантированная
          вероятность.
        </p>
        {!!params.get('document_id') && (
          <p>
            Документ: {params.get('document_id')}{' '}
            <button className="text-button" onClick={() => filter('document_id', '')}>
              Все документы
            </button>
          </p>
        )}
      </section>
      {error && <ErrorBox message={error} retry={() => setReload(reload + 1)} />}
      {!data && !error && <p role="status">Загружаем связи…</p>}
      {data && (
        <section aria-label="Список связей">
          <p>Найдено: {data.total}</p>
          {data.items.map((row) => (
            <article className={'panel relation-card ' + row.status} key={row.id}>
              <h2>
                <Link className="text-button" to={'/relationships/' + encodeURIComponent(row.id)}>
                  {relationTypes[row.type]}
                </Link>
              </h2>
              <p>
                <Link to={'/mentions/' + encodeURIComponent(row.source_endpoint)}>
                  {label(row, 'source')}
                </Link>{' '}
                {row.direction === 'symmetric' ? '↔' : '→'}{' '}
                <Link to={'/mentions/' + encodeURIComponent(row.target_endpoint)}>
                  {label(row, 'target')}
                </Link>
              </p>
              <RelationState row={row} />
            </article>
          ))}
          {!data.items.length && (
            <p>
              По этим фильтрам связи не найдены. Слабые предложения могут быть скрыты
              переключателем.
            </p>
          )}
          <nav className="pagination" aria-label="Страницы связей">
            <button
              disabled={offset === 0}
              onClick={() =>
                setParams({
                  ...Object.fromEntries(params),
                  offset: String(Math.max(0, offset - 20)),
                })
              }
            >
              Назад
            </button>
            <span>
              {offset + 1}–{Math.min(offset + 20, data.total)}
            </span>
            <button
              disabled={offset + 20 >= data.total || offset + 20 > 10000}
              onClick={() =>
                setParams({ ...Object.fromEntries(params), offset: String(offset + 20) })
              }
            >
              Далее
            </button>
          </nav>
        </section>
      )}
      {user?.role === 'researcher' ? (
        <ManualRelationshipForm onSaved={() => setReload(reload + 1)} />
      ) : (
        <p>Наблюдатель: доступен только просмотр.</p>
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
    try {
      await api.decideRelation(
        id,
        { ...body, request_id: pending.current.id },
        request.current.signal,
      );
      // Receipt success is followed by authoritative detail/history, never a local status guess.
      const fresh = await api.relationship(id, request.current.signal);
      setRow(fresh);
      setHistoryReload((value) => value + 1);
      setNotice('Решение сохранено.');
      pending.current = null;
    } catch (error) {
      if (!isAbort(error)) {
        if (error instanceof ApiError && error.status === 409) {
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
            <p>
              <Link
                className="text-button"
                to={'/mentions/' + encodeURIComponent(row.source_endpoint)}
              >
                {label(row, 'source')}
              </Link>{' '}
              {row.direction === 'symmetric' ? '↔' : '→'}{' '}
              <Link
                className="text-button"
                to={'/mentions/' + encodeURIComponent(row.target_endpoint)}
              >
                {label(row, 'target')}
              </Link>
            </p>
            <RelationState row={row} />
            <p>
              Последняя ревизия: {row.revision_id} (№{row.revision}). Проверена:{' '}
              {row.reviewed_revision_id || 'ещё не проверена'}.
            </p>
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
            <small>
              Алгоритм/конфигурация: {row.config_version} · входы: {row.input_fingerprint}
            </small>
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
            <p>Наблюдатель: доступен только просмотр.</p>
          )}
          {notice && <p role="status">{notice}</p>}
          <section className="panel relation-card">
            <h2>Источники последней ревизии</h2>
            <RelationshipSources refs={row.source_refs} />
          </section>
          {!!row.reviewed_revision_id && (
            <section className="panel relation-card">
              <h2>Источники проверенной ревизии</h2>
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
export function MentionPage() {
  const { id = '' } = useParams();
  const [data, setData] = useState<MentionCard | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    setData(null);
    setError('');
    void api
      .mention(id, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) setData(value);
      })
      .catch((error) => {
        if (!isAbort(error)) setError(errorText(error));
      });
    return () => controller.abort();
  }, [id]);
  return (
    <>
      <Link className="back-link" to="/relationships">
        ← Родственные связи
      </Link>
      <h1>Упоминание в документе</h1>
      {error && <ErrorBox message={error} />}
      {data && (
        <section className="panel relation-card">
          <h2>{data.record.record.mention.name.value || 'Имя неизвестно'}</h2>
          <p>
            {id} · {data.current ? 'Индекс актуален' : 'Индекс требует обновления'}
          </p>
          <blockquote>{data.record.record.mention.original_text}</blockquote>
          <Link
            className="text-button"
            to={'/relationships?participant_id=' + encodeURIComponent(id)}
          >
            Связи этого упоминания
          </Link>
          <p>Это упоминание, а не объединённая карточка Person.</p>
          <RelationshipSources
            refs={[
              {
                document_id: data.document_id,
                page_id: data.page_id,
                input_version_id: data.text_version_id,
                extraction_version_id: data.extraction_version_id,
              },
            ]}
          />
        </section>
      )}
    </>
  );
}
