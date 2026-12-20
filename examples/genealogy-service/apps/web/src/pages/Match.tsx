import { displayDetails } from '../structured/displayDetails';
import { useEffect, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { api, ApiError, errorText, isAbort } from '../api/client';
import type { MatchDetail } from '../api/matches';
import { useAuth } from '../auth/AuthProvider';
import { ErrorBox } from '../components/common';
import { RelationshipSources } from '../components/RelationshipSources';
import { object, valueText, uncertain, predicates, precisionLabels } from '../structured/evidence';
export const matchStatuses = {
  proposed: 'Предполагаемое совпадение',
  confirmed: 'Совпадение подтверждено исследователем',
  rejected: 'Совпадение отклонено',
};
export function MatchPage() {
  const { id = '' } = useParams();
  return <MatchReview key={id} id={id} />;
}
function MatchReview({ id }: { id: string }) {
  const { user } = useAuth();
  const [data, setData] = useState<MatchDetail | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [blocked, setBlocked] = useState(false);
  const [reload, setReload] = useState(0);
  const lock = useRef(false);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    setData(null);
    setError('');
    setBlocked(false);
    setNotice('');
    void api
      .match(id, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) setData(value);
      })
      .catch((error) => {
        if (!controller.signal.aborted && !isAbort(error)) setError(errorText(error));
      });
    return () => {
      controller.abort();
      pending.current?.abort();
    };
  }, [id, reload]);
  async function decide(action: 'confirm' | 'reject') {
    if (!data || !data.current || blocked || lock.current || user?.role !== 'researcher') return;
    lock.current = true;
    setBusy(true);
    setError('');
    setNotice('');
    const controller = new AbortController();
    pending.current = controller;
    let saved = false;
    try {
      await api.decideMatch(
        id,
        { action, revision_id: data.revision_id, reason: reason || null },
        controller.signal,
      );
      saved = true;
      const fresh = await api.match(id, controller.signal);
      if (!controller.signal.aborted) {
        setData(fresh);
        setNotice('Решение сохранено. Объединение персон не выполнялось.');
      }
    } catch (error) {
      if (!controller.signal.aborted && !isAbort(error)) {
        setBlocked(true);
        if (error instanceof ApiError && error.status === 409) {
          // Reload authoritative state without claiming that the failed decision succeeded.
          try {
            const fresh = await api.match(id, controller.signal);
            if (!controller.signal.aborted) setData(fresh);
          } catch {
            // Keep decisions blocked until the explicit refresh succeeds.
          }
        }
        setError(
          saved
            ? 'Решение сохранено, но повторное получение данных не удалось. Обновите данные.'
            : error instanceof ApiError && error.status === 409
              ? 'Ревизия или источники изменились. Обновите данные и проверьте основания заново.'
              : errorText(error) + ' Перед новым решением обновите данные.',
        );
      }
    } finally {
      lock.current = false;
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  return (
    <>
      <Link className="back-link" to="/relationships">
        ← Родственные связи
      </Link>
      <h1>Проверка совпадения</h1>
      {error && <ErrorBox message={error} retry={() => setReload(reload + 1)} />}
      {!data && !error && <p role="status">Загружаем совпадение…</p>}
      {data && (
        <>
          <section className={'panel relation-card ' + data.status}>
            <h2>{matchStatuses[data.status]}</h2>
            <p>{data.current ? 'Данные актуальны' : 'Данные устарели — решение недоступно'}</p>
            <p>
              Оценка алгоритма: {String(data.comparison.score ?? 'отсутствует')}. Оценка не
              подтверждает личность.
            </p>
            <p>
              Подтверждение сохраняет решение о совпадении без объединения персон и изменения
              исторических фактов.
            </p>
          </section>
          {[data.left, data.right].map((card) => (
            <section className="panel relation-card" key={card.mention_id}>
              <h2>
                <Link to={'/mentions/' + encodeURIComponent(card.mention_id)}>
                  {valueText(card.record.record.mention.name) || 'Имя неизвестно'}
                </Link>
              </h2>
              <blockquote>{card.record.record.mention.original_text}</blockquote>
              <dl>
                {card.record.record.facts.map((fact, index) => {
                  const value = uncertain(fact.value);
                  return (
                    <div key={String(fact.id || index)}>
                      <dt>{predicates[String(fact.predicate)] || String(fact.predicate)}</dt>
                      <dd>
                        {precisionLabels[value.precision]}: {valueText(value) || 'не указано'}
                      </dd>
                    </div>
                  );
                })}
              </dl>
              <details>
                <summary>Все извлечённые сведения</summary>
                <pre className="source-text">{displayDetails(card.record.record)}</pre>
              </details>
              <RelationshipSources
                refs={[
                  {
                    document_id: card.document_id,
                    page_id: card.page_id,
                    input_version_id: card.text_version_id,
                    extraction_version_id: card.extraction_version_id,
                  },
                ]}
              />
            </section>
          ))}
          <section className="panel relation-card">
            <h2>Основания, оценки и противоречия</h2>
            {Array.isArray(data.comparison.explanations) &&
              data.comparison.explanations.map((item, index) => (
                <p key={index}>
                  {String(
                    object(item).message || object(item).description || object(item).code || '',
                  )}
                </p>
              ))}
            <details>
              <summary>Полные основания сравнения</summary>
              <pre className="source-text">{displayDetails(data.comparison)}</pre>
            </details>
          </section>
          {user?.role === 'researcher' ? (
            <section className="panel relation-card">
              <h2>Решение исследователя</h2>
              <label>
                Основание решения
                <textarea
                  maxLength={2000}
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                />
              </label>
              <div className="relation-actions">
                <button
                  className="primary"
                  disabled={busy || blocked || !data.current}
                  onClick={() => void decide('confirm')}
                >
                  Подтвердить совпадение
                </button>
                <button
                  disabled={busy || blocked || !data.current}
                  onClick={() => void decide('reject')}
                >
                  Отклонить совпадение
                </button>
              </div>
            </section>
          ) : (
            <p>Наблюдатель: доступен только просмотр.</p>
          )}
        </>
      )}
      {notice && <p role="status">{notice}</p>}
    </>
  );
}
