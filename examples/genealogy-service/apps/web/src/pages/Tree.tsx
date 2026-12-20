import { useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { api } from '../api/client';
import type { MentionCard } from '../api/types';
import { useAuth } from '../auth/AuthProvider';
import { ErrorBox } from '../components/common';
import { RelationshipSources } from '../components/RelationshipSources';
import { PersonPicker } from '../persons/PersonPicker';
import { CatalogueEmpty } from '../persons/CatalogueEmpty';
import { personName, factValues, basicInfo } from '../persons/catalogue';
import { useRequest } from '../persons/useRequest';
import { loadTreeSnapshot } from '../tree/load';
import { buildGraph, graphWindow, statusLabels, typeLabels } from '../tree/graph';
import { participantLabel } from '../relationships/presentation';
import { TreeCanvas } from '../tree/TreeCanvas';

export function TreePage() {
  const { user } = useAuth();
  const [params, setParams] = useSearchParams();
  const documentId = params.get('document_id') || '';
  const participantId = params.get('participant_id') || '';
  const [reload, setReload] = useState(0);
  const [cleared, setCleared] = useState(false);
  const [proposed, setProposed] = useState(true);
  const [low, setLow] = useState(false);
  const [rejected, setRejected] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const [focusRequest, setFocusRequest] = useState(0);
  const [search, setSearch] = useState('');
  const [edgeId, setEdgeId] = useState<string | null>(null);
  const first = useRequest(
    JSON.stringify([participantId, documentId, cleared, reload]),
    (signal) =>
      participantId || cleared
        ? Promise.resolve(null)
        : documentId
          ? api.personCatalogue(
              new URLSearchParams({ document_id: documentId, limit: '20' }),
              signal,
            )
          : api.mentions('', 0, signal),
  );
  const person = useRequest(JSON.stringify([participantId, reload]), (signal) =>
    participantId ? api.mention(participantId, signal) : Promise.resolve(null),
  );
  const [knownChoice, setKnownChoice] = useState<MentionCard | null>(null);
  useEffect(() => {
    if (person.data) setKnownChoice(person.data);
  }, [person.data]);
  const pickerPerson =
    person.data || (knownChoice?.mention_id === participantId ? knownChoice : null);
  useEffect(() => {
    const candidate = first.data?.items.find((row) => !!row.mention_id?.trim());
    if (!participantId && !cleared && candidate) {
      const next = new URLSearchParams(params);
      next.set('participant_id', candidate.mention_id);
      setParams(next, { replace: true });
    }
  }, [first.data, participantId, cleared, params, setParams]);
  useEffect(() => {
    setSelected(participantId ? 'n:' + participantId : null);
    setEdgeId(null);
    setSearch('');
    setFocusRequest(0);
  }, [participantId]);
  const tree = useRequest(
    JSON.stringify([participantId, documentId, reload, person.data?.mention_id]),
    (signal) =>
      person.data ? loadTreeSnapshot(documentId, signal, participantId) : Promise.resolve(null),
  );
  const selectedId = selected?.startsWith('n:') ? selected.slice(2) : '';
  const detail = useRequest(JSON.stringify([selectedId, participantId, reload]), (signal) =>
    selectedId && selectedId !== participantId
      ? api.mention(selectedId, signal)
      : Promise.resolve(null),
  );
  const unnamed = [
    ...new Set(
      (tree.data?.rows || []).flatMap((row) => [
        ...(participantLabel(row, 'source') === 'Имя не указано' ? [row.source_endpoint] : []),
        ...(participantLabel(row, 'target') === 'Имя не указано' ? [row.target_endpoint] : []),
      ]),
    ),
  ]
    .filter((id) => id?.trim() && id !== participantId)
    .sort();
  const names = useRequest(JSON.stringify([unnamed, reload]), async (signal) => {
    const people: MentionCard[] = [];
    let failed = false;
    for (let cursor = 0; cursor < unnamed.length; cursor += 4) {
      signal.throwIfAborted();
      const batch = await Promise.allSettled(
        unnamed.slice(cursor, cursor + 4).map((id) => api.mention(id, signal)),
      );
      for (const result of batch) {
        if (result.status === 'fulfilled') people.push(result.value);
        else failed = true;
      }
    }
    return { people, failed };
  });
  const graph = useMemo(
    () =>
      buildGraph(tree.data?.rows || [], {
        proposed,
        rejected,
        lowConfidence: low,
        threshold: tree.data?.publicationThreshold,
        center: person.data || undefined,
        detail: detail.data || undefined,
        people: names.data?.people,
      }),
    [tree.data, proposed, rejected, low, person.data, detail.data, names.data],
  );
  const visible = useMemo(() => graphWindow(graph, selected), [graph, selected]);
  const selection = graph.nodes.find((node) => node.id === selected);
  const selectedPerson = selectedId === participantId ? person.data : detail.data;
  const matches = graph.nodes.filter((node) =>
    (node.label + ' ' + (node.summary || ''))
      .toLocaleLowerCase()
      .includes(search.trim().toLocaleLowerCase()),
  );
  const incident = graph.edges.filter(
    (edge) => edge.source === selected || edge.target === selected,
  );
  const selectedEdge = graph.edges.find((edge) => edge.relationId === edgeId);
  const relation = tree.data?.rows.find((row) => row.id === edgeId);
  const addPath =
    '/relationships?' +
    new URLSearchParams({ ...(participantId ? { participant_id: participantId } : {}) }) +
    '#manual-relationship';
  function choose(value: MentionCard | null) {
    setCleared(!value);
    const next = new URLSearchParams(params);
    if (value) next.set('participant_id', value.mention_id);
    else next.delete('participant_id');
    if (value && documentId && value.document_id !== documentId) next.delete('document_id');
    setParams(next);
  }
  function select(id: string) {
    setSelected(id);
    setEdgeId(null);
    setFocusRequest((value) => value + 1);
  }
  function refresh() {
    setReload((value) => value + 1);
  }
  const busy = first.loading || person.loading || (!!person.data && tree.loading);
  return (
    <>
      <header className="page-heading">
        <div>
          <p className="eyebrow">ИССЛЕДОВАНИЕ СВЯЗЕЙ</p>
          <h1>Генеалогическое дерево</h1>
          <p>
            Выберите человека по имени. Дерево покажет связанные с ним упоминания из документов.
            Одинаковые имена не объединяются автоматически.
          </p>
        </div>
      </header>
      <section className="panel tree-controls" aria-label="Настройки дерева">
        <PersonPicker
          id="tree-person"
          title="Относительно кого построить дерево"
          value={pickerPerson}
          onChange={choose}
          generation={reload}
        />
        {documentId && (
          <DocumentScope
            id={documentId}
            clear={() => {
              const next = new URLSearchParams(params);
              next.delete('document_id');
              setParams(next);
            }}
          />
        )}
        <details className="tree-options">
          <summary>Дополнительные параметры</summary>
          <label className="checkbox-row">
            <input
              type="checkbox"
              checked={proposed}
              onChange={(event) => setProposed(event.target.checked)}
            />
            Показать предполагаемые связи
          </label>
          <label className="checkbox-row">
            <input
              type="checkbox"
              checked={low}
              onChange={(event) => setLow(event.target.checked)}
            />
            Показать предположения с низкой уверенностью
          </label>
          <label className="checkbox-row">
            <input
              type="checkbox"
              checked={rejected}
              onChange={(event) => setRejected(event.target.checked)}
            />
            Показать отклонённые связи
          </label>
          <p className="muted">
            Оценка алгоритма помогает выбрать, что проверить. Даже высокая оценка не означает
            подтверждения исследователем. Слабые предположения скрыты по умолчанию
            {tree.data ? ` (ниже ${tree.data.publicationThreshold}%)` : ''}.
          </p>
        </details>
        <div className="relation-actions">
          <button disabled={busy} onClick={refresh}>
            Обновить дерево
          </button>
          <Link to="/persons">Каталог персон</Link>
          <Link to="/relationships">Список и проверка связей</Link>
        </div>
      </section>
      <div className="tree-legend" aria-label="Обозначения связей">
        <span className="tree-key confirmed">Подтверждено исследователем — сплошная</span>
        <span className="tree-key proposed">Предположение — пунктир</span>
        <span className="tree-key rejected">Отклонено — точки</span>
        <span>
          «!» — противоречия или замечания к структуре; подпись указывает устаревшие сведения.
          Стрелка ведёт от родителя к ребёнку.
        </span>
      </div>
      {busy && <p role="status">Загружаем дерево…</p>}
      {first.error && <ErrorBox message={first.error} retry={first.retry} />}
      {person.error && (
        <>
          <p>
            Не удалось загрузить выбранную запись. Выбор сохранён — повторите запрос или выберите
            другого человека.
          </p>
          <ErrorBox message={person.error} retry={person.retry} />
        </>
      )}
      {names.loading && unnamed.length > 0 && <p role="status">Загружаем имена участников…</p>}
      {names.data?.failed && (
        <p className="warning">
          Часть имён не загрузилась. Связи сохранены.{' '}
          <button onClick={names.retry}>Повторить загрузку имён</button>
        </p>
      )}
      {tree.error && <ErrorBox message={tree.error} retry={tree.retry} />}
      {!participantId && first.data?.total === 0 && documentId && (
        <div className="panel relation-card">
          <h2>По этому документу доступные записи о людях не найдены</h2>
          <p>
            Проверьте обработку документа или выберите человека из общего каталога. Упоминания
            появляются после извлечения сведений и добавления в поиск.
          </p>
          <Link to="/persons">Открыть каталог персон</Link>
        </div>
      )}
      {!participantId && first.data?.total === 0 && !documentId && (
        <CatalogueEmpty
          filtered={false}
          offset={0}
          canUpload={user?.role === 'researcher'}
          reset={refresh}
          firstPage={refresh}
          refresh={refresh}
        />
      )}
      {!participantId && cleared && (
        <p role="status">Выберите человека из списка, чтобы построить дерево.</p>
      )}
      {person.data && tree.data && (
        <>
          <h2 className="tree-title">Дерево: {personName(person.data)}</h2>
          <p role="status">
            Людей: {graph.nodes.length}; связей: {graph.edges.length}.{' '}
            {tree.data.rows.length > graph.edges.length &&
              `Скрыто настройками: ${tree.data.rows.length - graph.edges.length}.`}
            {graph.nodes.length > visible.nodes.length &&
              ` В видимой области: ${visible.nodes.length} людей и ${visible.edges.length} связей. Остальные сохранены: выберите человека в списке, чтобы увидеть его окружение.`}
          </p>
          {graph.nodes.length > 40 && (
            <p className="muted">
              Большое дерево открыто у центральной персоны. Для общего обзора нажмите «Вписать
              дерево»; при мелком масштабе подписи скрываются. Найти человека и перейти к его связям
              можно в списке.
            </p>
          )}
          {!!graph.conflicts && (
            <p className="warning">
              Замечания к структуре: {graph.conflicts} связей. Циклы или несовместимые поколения
              выделены, все связи сохранены. Расположение в одном ряду не доказывает родство.
            </p>
          )}
          {!!graph.missing && (
            <p className="warning">
              В {graph.missing} случаях участник не указан. Неполные связи сохранены с отдельными
              узлами.
            </p>
          )}
          {!graph.edges.length && (
            <div className="panel relation-card">
              <h2>
                {tree.data.rows.length
                  ? 'Связи скрыты настройками просмотра'
                  : 'Для этого человека родственные связи пока не найдены'}
              </h2>
              <p>
                {tree.data.rows.length
                  ? 'Раскройте дополнительные параметры, чтобы увидеть слабые предположения и отклонённые записи.'
                  : 'Связи появляются после обработки документов и проверки сведений. Дерево пока содержит только выбранное упоминание.'}
              </p>
              {documentId && (
                <p>
                  Дерево ограничено документом. Уберите это ограничение, чтобы проверить связи из
                  других источников.
                </p>
              )}
              <div className="relation-actions">
                <Link to="/persons">Открыть каталог персон</Link>
                {user?.role === 'researcher' && <Link to={addPath}>Добавить связь вручную</Link>}
              </div>
            </div>
          )}
          <div className="tree-layout">
            <TreeCanvas
              graph={visible}
              selected={selection?.id || null}
              central={'n:' + participantId}
              focusRequest={focusRequest}
              onSelect={select}
              onEdge={setEdgeId}
            />
            <aside className="panel tree-selection" aria-label="Участники дерева">
              <h2>Люди в дереве</h2>
              <label>
                Найти в этом дереве
                <input
                  type="search"
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                  placeholder="Имя или известное место"
                />
              </label>
              <label>
                Выбрать участника
                <select
                  size={7}
                  value={selection?.id || ''}
                  onChange={(event) => select(event.target.value)}
                >
                  <option value="" disabled>
                    Выберите человека
                  </option>
                  {matches.map((node) => (
                    <option key={node.id} value={node.id}>
                      {node.label}
                      {node.central ? ' · в центре дерева' : ''}
                      {node.summary ? ' · ' + node.summary : ''} · запись{' '}
                      {graph.nodes.indexOf(node) + 1}
                    </option>
                  ))}
                </select>
              </label>
              {!matches.length && (
                <p role="status">
                  По этому имени в дереве никто не найден. Измените запрос или найдите человека
                  через выбор над деревом.
                </p>
              )}
              {selection && (
                <section aria-label="Выбранный участник">
                  <h3>{selection.label}</h3>
                  {selection.central && <p className="badge">В центре дерева</p>}
                  {selectedPerson && (
                    <>
                      <p>
                        {selectedPerson.person_id
                          ? 'Упоминание установленной личности'
                          : 'Отдельное упоминание в документе'}
                      </p>
                      <p>
                        {factValues(selectedPerson, [
                          'birth_date',
                          'death_date',
                          'birth_place',
                          'residence',
                        ]) || 'Даты и места не указаны'}
                      </p>
                      <p>{basicInfo(selectedPerson)}</p>
                    </>
                  )}
                  {detail.loading && selectedId !== participantId && (
                    <p role="status">Загружаем сведения о человеке…</p>
                  )}
                  {detail.error && <ErrorBox message={detail.error} retry={detail.retry} />}
                  <div className="relation-actions">
                    <button onClick={() => setFocusRequest((value) => value + 1)}>
                      Центрировать на участнике
                    </button>
                    {selection.endpoint && (
                      <Link to={'/mentions/' + encodeURIComponent(selection.endpoint)}>
                        Открыть карточку
                      </Link>
                    )}
                    {selectedPerson && selectedId !== participantId && (
                      <button onClick={() => choose(selectedPerson)}>
                        Построить дерево от этого человека
                      </button>
                    )}
                  </div>
                  <h3>Связи участника ({incident.length})</h3>
                  <ul className="tree-relations">
                    {incident.map((edge) => (
                      <li key={edge.id}>
                        <button className="text-button" onClick={() => setEdgeId(edge.relationId)}>
                          {typeLabels[edge.type] || edge.type} · {statusLabels[edge.status]}
                          {edge.contradictory ? ' · Есть противоречия' : ''}
                          {edge.conflict ? ' · Замечания к структуре' : ''}
                          {edge.stale ? ' · Устаревшие сведения' : ''}
                        </button>
                        <button
                          className="text-button"
                          onClick={() =>
                            select(edge.source === selected ? edge.target : edge.source)
                          }
                        >
                          {
                            graph.nodes.find(
                              (node) =>
                                node.id === (edge.source === selected ? edge.target : edge.source),
                            )?.label
                          }
                        </button>
                      </li>
                    ))}
                  </ul>
                </section>
              )}
              {selectedEdge && relation && (
                <section className="tree-edge-detail" aria-label="Выбранная связь">
                  <h3>{typeLabels[selectedEdge.type] || selectedEdge.type}</h3>
                  <p>{statusLabels[selectedEdge.status]}</p>
                  {selectedEdge.contradictory && <p className="warning">Есть противоречия</p>}
                  {selectedEdge.conflict && <p className="warning">Замечания к структуре дерева</p>}
                  {selectedEdge.stale && <p className="warning">Устаревшие сведения</p>}
                  <p>
                    {selectedEdge.confidence === null
                      ? 'Добавлено исследователем · Оценка алгоритма отсутствует'
                      : `Оценка алгоритма: ${selectedEdge.confidence}%. Это не подтверждение исследователем.`}
                  </p>
                  <Link to={'/relationships/' + encodeURIComponent(selectedEdge.relationId)}>
                    Открыть связь и историю проверки
                  </Link>
                  <details>
                    <summary>Источники связи</summary>
                    <RelationshipSources refs={relation.source_refs} />
                  </details>
                </section>
              )}
            </aside>
          </div>
        </>
      )}
    </>
  );
}
function DocumentScope({ id, clear }: { id: string; clear: () => void }) {
  const doc = useRequest(id, (signal) => api.document(id, signal));
  return (
    <div>
      <p>
        Только связи из документа:{' '}
        <Link to={'/documents/' + encodeURIComponent(id)}>
          {doc.data?.title || 'Открыть документ'}
        </Link>
      </p>
      {doc.error && <ErrorBox message={doc.error} retry={doc.retry} />}
      <button onClick={clear}>Показать связи из всех документов</button>
    </div>
  );
}
