import { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import type { Relation } from '../api/types';
import { errorText, isAbort } from '../api/client';
import { ErrorBox } from '../components/common';
import { loadTree } from '../tree/load';
import { buildGraph, graphWindow, statusLabels, typeLabels } from '../tree/graph';
import { TreeCanvas } from '../tree/TreeCanvas';

export function TreePage() {
  const [params, setParams] = useSearchParams();
  const documentId = params.get('document_id') || '';
  const participantId = params.get('participant_id') || '';
  const [participantDraft, setParticipantDraft] = useState(participantId);
  useEffect(() => setParticipantDraft(participantId), [participantId]);
  const previousDocument = useRef(documentId);
  const [documentDraft, setDocumentDraft] = useState(documentId);
  const [rows, setRows] = useState<Relation[] | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);
  const [proposed, setProposed] = useState(true);
  const [rejected, setRejected] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const [focusRequest, setFocusRequest] = useState(0);
  const [search, setSearch] = useState('');
  const [edgeId, setEdgeId] = useState<string | null>(null);
  useEffect(() => setDocumentDraft(documentId), [documentId]);
  useEffect(() => {
    const controller = new AbortController();
    if (previousDocument.current !== documentId) {
      setRows(null);
      previousDocument.current = documentId;
    }
    setError('');
    setBusy(true);
    void loadTree(documentId, controller.signal, participantId)
      .then((value) => {
        if (!controller.signal.aborted) {
          setRows(value);
          setBusy(false);
        }
      })
      .catch((error) => {
        if (!controller.signal.aborted && !isAbort(error)) {
          setError(errorText(error));
          setBusy(false);
        }
      });
    return () => controller.abort();
  }, [documentId, participantId, reload]);
  const graph = useMemo(
    () => buildGraph(rows || [], { proposed, rejected }),
    [rows, proposed, rejected],
  );
  useEffect(() => {
    if (participantId && graph.nodes.some((node) => node.endpoint === participantId))
      setSelected('n:' + participantId);
  }, [participantId, graph]);
  const selection = graph.nodes.find((node) => node.id === selected);
  const visible = useMemo(() => graphWindow(graph, selected), [graph, selected]);
  const matches = graph.nodes.filter((node) =>
    (node.label + ' ' + node.endpoint).toLocaleLowerCase().includes(search.toLocaleLowerCase()),
  );
  const incident = graph.edges.filter(
    (edge) => edge.source === selected || edge.target === selected,
  );
  const selectedEdge = graph.edges.find((edge) => edge.relationId === edgeId);
  function select(id: string) {
    setSelected(id);
    setEdgeId(null);
  }
  return (
    <>
      <header className="page-heading">
        <div>
          <p className="eyebrow">ИССЛЕДОВАНИЕ СВЯЗЕЙ</p>
          <h1>Генеалогическое дерево</h1>
          <p>
            Люди и родственные связи из документов. Узлы — отдельные упоминания; совпадающие имена
            не объединяются автоматически.
          </p>
        </div>
      </header>
      <section className="panel tree-controls" aria-label="Настройки дерева">
        <form
          onSubmit={(event) => {
            event.preventDefault();
            const next = new URLSearchParams();
            if (documentDraft.trim()) next.set('document_id', documentDraft.trim());
            if (participantDraft.trim()) next.set('participant_id', participantDraft.trim());
            setParams(next);
          }}
        >
          <label>
            ID документа (пусто — все документы)
            <input
              value={documentDraft}
              maxLength={200}
              onChange={(event) => setDocumentDraft(event.target.value)}
            />
          </label>
          <label>
            ID участника (центр связанного графа)
            <input
              value={participantDraft}
              maxLength={200}
              onChange={(event) => setParticipantDraft(event.target.value)}
            />
          </label>
          <button type="submit">Показать</button>
        </form>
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
            checked={rejected}
            onChange={(event) => setRejected(event.target.checked)}
          />
          Показать отклонённые связи
        </label>
        <button disabled={busy} onClick={() => setReload((value) => value + 1)}>
          Обновить дерево
        </button>
        <Link className="text-button" to="/relationships">
          Список и проверка связей
        </Link>
      </section>
      <div className="tree-legend" aria-label="Обозначения связей">
        <span className="tree-key confirmed">Подтверждено — сплошная</span>
        <span className="tree-key proposed">Предположение — пунктир</span>
        <span className="tree-key rejected">Отклонено — точки</span>
        <span>Бледная линия — устаревшие данные; оранжевая — противоречивая структура.</span>
      </div>
      {busy && <p role="status">Загружаем дерево…</p>}
      {error && <ErrorBox message={error} retry={() => setReload((value) => value + 1)} />}
      {rows && (
        <>
          {(busy || error) && (
            <p className="warning">
              Показано предыдущее состояние дерева. Актуальность ещё не подтверждена.
            </p>
          )}
          {participantId && !graph.nodes.some((node) => node.endpoint === participantId) && (
            <p className="warning">
              Участник не найден в загруженных связях. Уточните документ или настройки отображения.
            </p>
          )}
          <p role="status">
            Участников: {graph.nodes.length}; связей: {graph.edges.length}.
            {graph.nodes.length > visible.nodes.length &&
              ` В окне: ${visible.nodes.length} участников, ${visible.edges.length} связей.
          Остальные сохранены в данных: выберите участника, чтобы перейти к его окружению.`}
          </p>
          {!!graph.conflicts && (
            <p className="warning">
              Циклы или противоречивые поколения: {graph.conflicts} связей. Они сохранены и
              выделены. Расположение в одном ряду не доказывает родство.
            </p>
          )}
          {!!graph.missing && (
            <p className="warning">
              Не указан участник: {graph.missing}. Неполные связи сохранены с отдельными узлами.
            </p>
          )}
          {!graph.nodes.length ? (
            <p>Связей для дерева нет. Проверьте документ и настройки отображения.</p>
          ) : (
            <div className="tree-layout">
              <TreeCanvas
                graph={visible}
                selected={selection?.id || null}
                focusRequest={focusRequest}
                onSelect={select}
                onEdge={setEdgeId}
              />
              <aside className="panel tree-selection" aria-label="Участники дерева">
                <h2>Участники</h2>
                <label>
                  Поиск участника
                  <input value={search} onChange={(event) => setSearch(event.target.value)} />
                </label>
                <label>
                  Выбрать участника
                  <select
                    size={7}
                    value={selection?.id || ''}
                    onChange={(event) => select(event.target.value)}
                  >
                    <option value="" disabled>
                      Выберите участника
                    </option>
                    {matches.map((node) => (
                      <option key={node.id} value={node.id}>
                        {node.label} · {node.endpoint || 'нет ID'}
                      </option>
                    ))}
                  </select>
                </label>
                {!matches.length && <p>Участники не найдены.</p>}
                {selection && (
                  <section aria-label="Выбранный участник">
                    <h3>{selection.label}</h3>
                    <button onClick={() => setSelected(null)}>Снять выделение</button>
                    <p className="muted">{selection.endpoint || 'Участник не указан'}</p>
                    <button onClick={() => setFocusRequest((value) => value + 1)}>
                      Центрировать на участнике
                    </button>
                    {selection.endpoint && (
                      <p>
                        <Link
                          className="text-button"
                          to={'/mentions/' + encodeURIComponent(selection.endpoint)}
                        >
                          Открыть карточку
                        </Link>
                      </p>
                    )}
                    <h3>Связи участника ({incident.length})</h3>
                    <ul className="tree-relations">
                      {incident.map((edge) => (
                        <li key={edge.id}>
                          <Link
                            className="text-button"
                            to={'/relationships/' + encodeURIComponent(edge.relationId)}
                          >
                            {typeLabels[edge.type] || edge.type} · {statusLabels[edge.status]}
                            {edge.stale ? ' · устаревшие данные' : ''}
                            {edge.conflict ? ' · противоречивая структура' : ''}
                          </Link>
                          <button
                            className="text-button"
                            onClick={() =>
                              select(edge.source === selected ? edge.target : edge.source)
                            }
                          >
                            {
                              graph.nodes.find(
                                (node) =>
                                  node.id ===
                                  (edge.source === selected ? edge.target : edge.source),
                              )?.label
                            }
                          </button>
                        </li>
                      ))}
                    </ul>
                  </section>
                )}
                {selectedEdge && (
                  <p>
                    <Link
                      className="text-button"
                      to={'/relationships/' + encodeURIComponent(selectedEdge.relationId)}
                    >
                      {typeLabels[selectedEdge.type] || selectedEdge.type} ·{' '}
                      {statusLabels[selectedEdge.status]} — открыть связь
                    </Link>
                  </p>
                )}
              </aside>
            </div>
          )}
        </>
      )}
    </>
  );
}
