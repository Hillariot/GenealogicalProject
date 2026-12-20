import { displayDetails } from '../structured/displayDetails';
import { useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { api, errorText, isAbort } from '../api/client';
import type { MentionCard, RelationList } from '../api/types';
import type { MatchList } from '../api/matches';
import { RelationshipSources } from '../components/RelationshipSources';
import { ErrorBox } from '../components/common';
import { object, uncertain, valueText, predicates, precisionLabels } from '../structured/evidence';
import { RelationState, relationTypes } from './Relationships';
import { matchStatuses } from './Match';

export function MentionPage({ openList = false }: { openList?: boolean }) {
  const { id = '' } = useParams();
  return <MentionDetails key={id} id={id} openList={openList} />;
}
function MentionDetails({ id, openList }: { id: string; openList: boolean }) {
  const [data, setData] = useState<MentionCard | null>(null);
  const [error, setError] = useState('');
  const [reload, setReload] = useState(0);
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
        if (!controller.signal.aborted && !isAbort(error)) setError(errorText(error));
      });
    return () => controller.abort();
  }, [id, reload]);
  const mention = data?.record.record.mention;
  return (
    <>
      <Link className="back-link" to="/relationships">
        ← Родственные связи
      </Link>
      <p>
        <Link to="/persons">Каталог персон</Link> ·{' '}
        <Link to={'/persons/' + encodeURIComponent(id) + '/matches'}>Совпадения упоминания</Link>
      </p>
      <h1>Упоминание в документе</h1>
      {error && <ErrorBox message={error} retry={() => setReload(reload + 1)} />}
      {!data && !error && <p role="status">Загружаем карточку…</p>}
      {data && mention && (
        <>
          <section className="panel relation-card">
            <h2>{valueText(mention.name) || 'Имя неизвестно'}</h2>
            <p>
              {precisionLabels[mention.name.precision]} ·{' '}
              {data.current ? 'Индекс актуален' : 'Индекс требует обновления'}
            </p>
            <p>Это упоминание, а не объединённая карточка Person.</p>
            <blockquote className="preserve">{mention.original_text}</blockquote>
            {openList && (
              <p>
                <Link to={'/persons/openlist?' + new URLSearchParams({ mention: id })}>
                  Сравнить с «Открытым списком»
                </Link>
              </p>
            )}
            <h3>Извлечённые сведения</h3>
            {data.record.record.facts.length ? (
              data.record.record.facts.map((fact, index) => {
                const value = uncertain(fact.value);
                return (
                  <article key={String(fact.id || index)} className="relation-source">
                    <h4>{predicates[String(fact.predicate)] || String(fact.predicate)}</h4>
                    <p>
                      {precisionLabels[value.precision]}: {valueText(value) || 'не указано'}
                    </p>
                    {value.original && <p>Исходное значение: {value.original}</p>}
                    {!!fact.calendar && (
                      <p>
                        Календарь:{' '}
                        {(
                          {
                            unknown: 'не установлен',
                            julian: 'юлианский',
                            gregorian: 'григорианский',
                          } as Record<string, string>
                        )[String(fact.calendar)] || String(fact.calendar)}
                      </p>
                    )}
                    {!!fact.basis && <p>Основание: {String(fact.basis)}</p>}
                    {Array.isArray(fact.contradicts_ids) && !!fact.contradicts_ids.length && (
                      <p className="warning">
                        Противоречит фактам: {fact.contradicts_ids.join(', ')}
                      </p>
                    )}
                    <RelationshipSources refs={sourceRefs(fact.source_refs, data)} />
                    <details>
                      <summary>Полные сведения факта</summary>
                      <pre className="source-text">{displayDetails(fact)}</pre>
                    </details>
                  </article>
                );
              })
            ) : (
              <p>Биографические сведения не извлечены.</p>
            )}
            <details>
              <summary>Все сведения упоминания, варианты имени и оценки</summary>
              <pre className="source-text">{displayDetails(mention)}</pre>
            </details>
          </section>
          <section className="panel relation-card">
            <h2>Исторические источники</h2>
            <RelationshipSources refs={sourceRefs(mention.source_refs, data)} />
          </section>
          <Related id={id} />
          <section className="panel relation-card">
            <h2>Генеалогическое дерево</h2>
            <Link
              to={
                '/tree?' +
                new URLSearchParams({ document_id: data.document_id, participant_id: id })
              }
            >
              Открыть дерево документа
            </Link>
          </section>
        </>
      )}
    </>
  );
}
function sourceRefs(value: unknown, data: MentionCard): Record<string, unknown>[] {
  const refs =
    Array.isArray(value) && value.length
      ? value.map(object)
      : [{ document_id: data.document_id, page_id: data.page_id }];
  return refs.map((ref) => ({
    ...ref,
    ...(ref.document_id === data.document_id &&
    (ref.page_id == null || ref.page_id === data.page_id)
      ? {
          page_id: data.page_id,
          input_version_id: data.text_version_id,
          extraction_version_id: data.extraction_version_id,
        }
      : {}),
  }));
}
function Related({ id }: { id: string }) {
  const [relations, setRelations] = useState<RelationList | null>(null);
  const [matches, setMatches] = useState<MatchList | null>(null);
  const [relationError, setRelationError] = useState('');
  const [matchError, setMatchError] = useState('');
  const [relationOffset, setRelationOffset] = useState(0);
  const [matchOffset, setMatchOffset] = useState(0);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setRelations(null);
    setRelationError('');
    const query = new URLSearchParams({
      participant_id: id,
      include_low_confidence: 'true',
      include_stale: 'true',
      include_rejected: 'true',
      limit: '20',
      offset: String(relationOffset),
    });
    void api
      .relationships(query, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) setRelations(value);
      })
      .catch((error) => {
        if (!controller.signal.aborted && !isAbort(error)) setRelationError(errorText(error));
      });
    return () => controller.abort();
  }, [id, relationOffset, retry]);
  useEffect(() => {
    const controller = new AbortController();
    setMatches(null);
    setMatchError('');
    void api
      .matches(id, matchOffset, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) setMatches(value);
      })
      .catch((error) => {
        if (!controller.signal.aborted && !isAbort(error)) setMatchError(errorText(error));
      });
    return () => controller.abort();
  }, [id, matchOffset, retry]);
  return (
    <>
      <section className="panel relation-card">
        <h2>Связи этого упоминания</h2>
        {relationError && <ErrorBox message={relationError} retry={() => setRetry(retry + 1)} />}
        {!relations && !relationError && <p role="status">Загружаем связи…</p>}
        {relations && (
          <>
            {!relations.items.length && <p>Связи не найдены.</p>}
            {relations.items.map((row) => {
              const other = row.source_endpoint === id ? row.target_endpoint : row.source_endpoint;
              const otherName =
                object(row.result[row.source_endpoint === id ? 'object' : 'subject']).label ||
                other;
              return (
                <article key={row.id} className={'panel relation-card ' + row.status}>
                  <h3>{relationTypes[row.type]}</h3>
                  <p>
                    {row.source_endpoint === id
                      ? 'Текущее упоминание — начало связи'
                      : 'Текущее упоминание — конец связи'}
                  </p>
                  <Link to={'/mentions/' + encodeURIComponent(other)}>
                    Карточка: {String(otherName)}
                  </Link>
                  <RelationState row={row} />
                  <Link to={'/relationships/' + encodeURIComponent(row.id)}>
                    Основания и проверка связи
                  </Link>
                </article>
              );
            })}
            <Pager
              offset={relationOffset}
              total={relations.total}
              change={setRelationOffset}
              label="Страницы связей карточки"
            />
          </>
        )}
      </section>
      <section className="panel relation-card">
        <h2>Предполагаемые совпадения</h2>
        <p>
          Подтверждение совпадения сохраняет решение исследователя. Автоматическое объединение
          персон не выполняется.
        </p>
        {matchError && <ErrorBox message={matchError} retry={() => setRetry(retry + 1)} />}
        {!matches && !matchError && <p role="status">Загружаем совпадения…</p>}
        {matches && (
          <>
            {!matches.items.length && <p>Сохранённых совпадений нет.</p>}
            {matches.items.map((row) => (
              <article className={'panel relation-card ' + row.status} key={row.id}>
                <h3>
                  <Link to={'/mentions/' + encodeURIComponent(row.candidate.mention_id)}>
                    {valueText(row.candidate.record.record.mention.name) || 'Имя неизвестно'}
                  </Link>
                </h3>
                <p>
                  {matchStatuses[row.status]} ·{' '}
                  {row.current ? 'Данные актуальны' : 'Данные устарели'}
                </p>
                <p>Оценка алгоритма: {String(row.comparison.score ?? 'отсутствует')}</p>
                <Link to={'/matches/' + encodeURIComponent(row.id)}>
                  Сравнить и проверить совпадение
                </Link>
              </article>
            ))}
            <Pager
              offset={matchOffset}
              total={matches.total}
              change={setMatchOffset}
              label="Страницы совпадений"
            />
          </>
        )}
      </section>
    </>
  );
}
function Pager({
  offset,
  total,
  change,
  label,
}: {
  offset: number;
  total: number;
  change: (n: number) => void;
  label: string;
}) {
  return (
    <nav className="pagination" aria-label={label}>
      <button disabled={!offset} onClick={() => change(Math.max(0, offset - 20))}>
        Назад
      </button>
      <span>
        {total ? offset + 1 : 0}–{Math.min(offset + 20, total)} из {total}
      </span>
      <button
        disabled={offset + 20 >= total || offset + 20 > 10000}
        onClick={() => change(offset + 20)}
      >
        Далее
      </button>
    </nav>
  );
}
