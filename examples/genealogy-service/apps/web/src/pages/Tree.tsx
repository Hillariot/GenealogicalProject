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
import { fold, openBranches, reveal, scope, type Mode, type Direction } from '../tree/view';
import { overviewSnapshot, loadTreeSnapshot } from '../tree/load';
import { buildGraph, statusLabels, typeLabels } from '../tree/graph';
import { participantLabel } from '../relationships/presentation';
import { TreeCanvas } from '../tree/TreeCanvas';

export function TreePage() {
  const { user } = useAuth();
  const [params, setParams] = useSearchParams();
  const documentId = params.get('document_id') || '';
  const [mode, setMode] = useState<Mode>(() =>
    params.get('mode') === 'overview' ? 'overview' : 'family',
  );
  const overview = mode === 'overview';
  const [up, setUp] = useState(0),
    [down, setDown] = useState(0);
  const [folds, setFolds] = useState(() => openBranches());
  const [cancelled, setCancelled] = useState(false);
  const participantId = overview ? '' : params.get('participant_id') || '';
  const root = participantId ? 'n:' + participantId : '';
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
    JSON.stringify([participantId, documentId, cleared, reload, overview]),
    (signal) =>
      participantId || cleared || overview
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
    if (!overview && !participantId && !cleared && candidate) {
      const next = new URLSearchParams(params);
      next.set('participant_id', candidate.mention_id);
      setParams(next, { replace: true });
    }
  }, [first.data, participantId, cleared, params, setParams, overview]);
  useEffect(() => {
    setSelected(participantId ? 'n:' + participantId : null);
    setEdgeId(null);
    setSearch('');
    setFocusRequest(0);
    setFolds(openBranches(root));
    setCancelled(false);
  }, [participantId, documentId, overview]);
  const tree = useRequest(
    JSON.stringify([
      participantId,
      documentId,
      reload,
      person.data?.mention_id,
      overview,
      cancelled,
    ]),
    (signal) =>
      cancelled
        ? Promise.resolve(null)
        : overview
          ? overviewSnapshot(documentId, signal)
          : person.data
            ? loadTreeSnapshot(documentId, signal, participantId)
            : Promise.resolve(null),
  );
  const selectedId = selected?.startsWith('n:') ? selected.slice(2) : '';
  const detail = useRequest(JSON.stringify([selectedId, participantId, reload]), (signal) =>
    selectedId && selectedId !== participantId
      ? api.mention(selectedId, signal)
      : Promise.resolve(null),
  );
  const unnamed = useMemo(
    () =>
      overview
        ? []
        : [
            ...new Set(
              (tree.data?.rows || []).flatMap((row) => [
                ...(participantLabel(row, 'source') === 'Имя не указано'
                  ? [row.source_endpoint]
                  : []),
                ...(participantLabel(row, 'target') === 'Имя не указано'
                  ? [row.target_endpoint]
                  : []),
              ]),
            ),
          ]
            .filter((id) => id?.trim() && id !== participantId)
            .sort(),
    [tree.data, overview, participantId],
  );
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
        overview,
        people: tree.data?.people || names.data?.people,
      }),
    [tree.data, proposed, rejected, low, person.data, overview, names.data],
  );
  const scoped = useMemo(() => scope(graph, root, mode, up, down), [graph, root, mode, up, down]);
  const visible = useMemo(() => fold(scoped, folds), [scoped, folds]);
  const index = useMemo(
    () => new Map(graph.nodes.map((node, i) => [node.id, { node, number: i + 1 }])),
    [graph],
  );
  const found = useMemo(() => {
    const ids = new Set(
      (tree.data?.rows ?? [])
        .flatMap((r) => [r.source_endpoint, r.target_endpoint])
        .filter((id) => id?.trim()),
    );
    for (const n of graph.nodes) if (n.endpoint) ids.add(n.endpoint);
    return ids.size;
  }, [tree.data, graph]);
  const shown = visible.nodes.filter((n) => !n.missing).length;
  const original = selected ? index.get(selected)?.node : undefined;
  const selection =
    original && detail.data && detail.data.mention_id === original.endpoint
      ? {
          ...original,
          label: personName(detail.data),
          dates: factValues(detail.data, ['birth_date', 'death_date']),
          places: factValues(detail.data, ['birth_place', 'residence', 'occupation', 'estate']),
          summary: factValues(detail.data, [
            'birth_date',
            'death_date',
            'birth_place',
            'residence',
          ]),
        }
      : original;
  function toggle(dir: Direction) {
    if (!selected) return;
    if (folds.solo) {
      const next = openBranches(selected);
      next[dir === 'up' ? 'down' : 'up'].add(selected);
      setFolds(next);
      return;
    }
    const set = new Set(folds[dir]);
    if (set.has(selected)) set.delete(selected);
    else set.add(selected);
    setFolds({ ...folds, anchor: selected, solo: undefined, [dir]: set });
  }
  function changeMode(next: Mode) {
    if (!overview && next !== 'overview' && root && root !== selected)
      setFocusRequest((n) => n + 1);
    setMode(next);
    setFolds(openBranches(root));
    setSelected(root || null);
    setEdgeId(null);
    setCancelled(false);
  }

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
    if (overview) setMode('family');
    setCancelled(false);
    setCleared(!value);
    const next = new URLSearchParams(params);
    if (value) next.set('participant_id', value.mention_id);
    else next.delete('participant_id');
    if (value && documentId && value.document_id !== documentId) next.delete('document_id');
    setParams(next);
  }
  function select(id: string, focus = true) {
    if (!scoped.nodes.some((n) => n.id === id)) changeMode('family');
    else if (!visible.nodes.some((n) => n.id === id)) setFolds(reveal(scoped, folds, id));
    setSelected(id);
    setEdgeId(null);
    if (focus) setFocusRequest((value) => value + 1);
  }
  function refresh() {
    setCancelled(false);
    setReload((value) => value + 1);
  }
  const busy = first.loading || person.loading || ((overview || !!person.data) && tree.loading);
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
      {documentId && params.get('mode') === 'overview' && (
        <p className="muted">
          Обзор включает доступные упоминания и отношения документа. Если извлечение продолжается,
          после сохранения новых результатов обновите дерево.{' '}
          <Link to={'/documents/' + encodeURIComponent(documentId)}>
            К состоянию обработки документа
          </Link>
        </p>
      )}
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
        <div className="tree-modes">
          <label>
            Показать
            <select value={mode} onChange={(e) => changeMode(e.target.value as Mode)}>
              <option value="family">Вся связанная семья</option>
              <option value="up">Только предки</option>
              <option value="down">Только потомки</option>
              <option value="both">Предки и потомки</option>
              <option value="overview">Обзор всех записей</option>
            </select>
          </label>
          {(mode === 'up' || mode === 'both') && (
            <label>
              Поколений предков
              <input
                type="number"
                min={0}
                value={up || ''}
                placeholder="Все"
                onChange={(e) => {
                  setUp(Math.max(0, Math.floor(+e.target.value)));
                  changeMode(mode);
                }}
              />
            </label>
          )}
          {(mode === 'down' || mode === 'both') && (
            <label>
              Поколений потомков
              <input
                type="number"
                min={0}
                value={down || ''}
                placeholder="Все"
                onChange={(e) => {
                  setDown(Math.max(0, Math.floor(+e.target.value)));
                  changeMode(mode);
                }}
              />
            </label>
          )}
          <button
            onClick={() => {
              setUp(0);
              setDown(0);
              changeMode(overview || !root ? 'overview' : 'family');
              setProposed(true);
              setLow(true);
            }}
          >
            Без ограничения глубины
          </button>
        </div>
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
          Фиолетовые линии соединяют супругов. Синие рамки отмечают предков, зелёные — потомков. «!»
          — противоречия или замечания к структуре; подпись указывает устаревшие сведения. Стрелка
          ведёт от родителя к ребёнку.
        </span>
      </div>
      {busy && <p role="status">Загружаем дерево…</p>}
      {busy && tree.loading && (overview || person.data) && (
        <button onClick={() => setCancelled(true)}>Отменить загрузку</button>
      )}
      {cancelled && (
        <p role="status">Загрузка остановлена. Нажмите «Обновить дерево», чтобы повторить.</p>
      )}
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
      {!overview && !participantId && first.data?.total === 0 && documentId && (
        <div className="panel relation-card">
          <h2>По этому документу доступные записи о людях не найдены</h2>
          <p>
            Проверьте обработку документа или выберите человека из общего каталога. Упоминания
            появляются после извлечения сведений и добавления в поиск.
          </p>
          <Link to="/persons">Открыть каталог персон</Link>
        </div>
      )}
      {!overview && !participantId && first.data?.total === 0 && !documentId && (
        <CatalogueEmpty
          filtered={false}
          offset={0}
          canUpload={user?.role === 'researcher'}
          reset={refresh}
          firstPage={refresh}
          refresh={refresh}
        />
      )}
      {!overview && !participantId && cleared && (
        <p role="status">Выберите человека из списка, чтобы построить дерево.</p>
      )}
      {(person.data || overview) && tree.data && (
        <>
          <h2 className="tree-title">
            {person.data ? 'Дерево: ' + personName(person.data) : 'Обзор всех записей'}
          </h2>
          <p role="status">
            Найдено людей: {found} · Показано: {shown} · Скрыто: {found - shown} · Связей:{' '}
            {visible.edges.length} из {tree.data.rows.length}.
            {tree.data.rows.length > graph.edges.length &&
              ' Часть связей скрыта дополнительными параметрами.'}
            {scoped.nodes.length < graph.nodes.length &&
              ' Включено ограничение по поколению или направлению.'}
            {(folds.solo || folds.up.size > 0 || folds.down.size > 0) && ' Есть свёрнутые ветви.'}
          </p>
          {graph.nodes.length > 40 && !overview && (
            <p className="muted">
              Большое дерево открыто у центральной персоны. Нажмите «Вписать дерево» для обзора или
              найдите запись по имени.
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
          {overview && !graph.edges.length && (
            <p>В обзоре нет видимых связей. Проверьте дополнительные параметры.</p>
          )}
          {!overview && !graph.edges.length && (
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
              central={root}
              detail={selection}
              folds={folds}
              edgeId={edgeId}
              focusRequest={focusRequest}
              onSelect={(id) => select(id, false)}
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
                  aria-label="Выбрать участника"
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
                      {index.get(node.id)!.number}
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
              <div className="relation-actions">
                {selected && selection && (
                  <>
                    {(['up', 'down'] as const).map((dir) => (
                      <button
                        key={dir}
                        disabled={
                          !folds[dir].has(selected) &&
                          !incident.some(
                            (e) => e.directed && (dir === 'up' ? e.target : e.source) === selected,
                          )
                        }
                        onClick={() => toggle(dir)}
                      >
                        {folds.solo || folds[dir].has(selected) ? 'Развернуть' : 'Свернуть'}{' '}
                        {dir === 'up' ? 'предков' : 'потомков'}
                      </button>
                    ))}
                    <button onClick={() => setFolds({ ...openBranches(selected), solo: selected })}>
                      Свернуть всё
                    </button>
                  </>
                )}
                <button onClick={() => setFolds(openBranches(root))}>Развернуть всё</button>
              </div>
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
                    {selectedPerson?.document_id && (
                      <Link to={'/documents/' + encodeURIComponent(selectedPerson.document_id)}>
                        К документу
                      </Link>
                    )}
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
                            index.get(edge.source === selected ? edge.target : edge.source)?.node
                              .label
                          }
                        </button>
                      </li>
                    ))}
                  </ul>
                </section>
              )}
              {selectedEdge && relation && (
                <section className="tree-edge-detail" aria-label="Выбранная связь">
                  <p>
                    {index.get(selectedEdge.source)?.node.label} {selectedEdge.directed ? '→' : '↔'}{' '}
                    {index.get(selectedEdge.target)?.node.label}
                  </p>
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
