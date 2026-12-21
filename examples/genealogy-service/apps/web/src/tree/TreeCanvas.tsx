import { useEffect, useRef, useState } from 'react';
import type { Core } from 'cytoscape';
import { fit, mountPlot, zoomAt } from './paint';
import type { Folds } from './view';
import type { TreeGraph, TreeNode } from './graph';
import { createTreeRenderer, graphElements } from './renderer';

export function TreeCanvas({
  graph,
  selected,
  central,
  focusRequest,
  folds,
  detail,
  edgeId,
  onSelect,
  onEdge,
}: {
  graph: TreeGraph;
  selected: string | null;
  central: string;
  focusRequest: number;
  folds?: Folds;
  detail?: TreeNode;
  edgeId?: string | null;
  onSelect: (id: string) => void;
  onEdge: (id: string) => void;
}) {
  const mini = useRef<HTMLCanvasElement>(null);
  const plot = useRef<ReturnType<typeof mountPlot> | null>(null);
  const home = useRef<{ zoom: number; pan: { x: number; y: number } } | null>(null);
  const container = useRef<HTMLDivElement>(null);
  const engine = useRef<Core | null>(null);
  const callbacks = useRef({ onSelect, onEdge });
  const [error, setError] = useState('');
  const initialized = useRef(false);
  const pendingCenter = useRef(false);
  useEffect(() => {
    callbacks.current = { onSelect, onEdge };
  }, [onSelect, onEdge]);
  useEffect(() => {
    let observer: ResizeObserver | undefined;
    try {
      const cy = createTreeRenderer(
        container.current!,
        (id) => callbacks.current.onSelect(id),
        (id) => callbacks.current.onEdge(id),
      );
      engine.current = cy;
      if (cy.container()) plot.current = mountPlot(cy, container.current!, mini.current!);
      if (typeof ResizeObserver !== 'undefined') {
        let previous = { width: cy.width(), height: cy.height() };
        observer = new ResizeObserver(() => {
          const pan = cy.pan();
          cy.resize();
          const next = { width: cy.width(), height: cy.height() };
          if (previous.width && previous.height)
            cy.pan({
              x: pan.x + (next.width - previous.width) / 2,
              y: pan.y + (next.height - previous.height) / 2,
            });
          previous = next;
        });
        observer.observe(container.current!);
      }
    } catch {
      setError('Не удалось запустить графическое дерево. Используйте список участников и связей.');
    }
    return () => {
      observer?.disconnect();
      plot.current?.destroy();
      plot.current = null;
      engine.current?.destroy();
      engine.current = null;
      initialized.current = false;
    };
  }, []);
  useEffect(() => {
    initialized.current = false;
    pendingCenter.current = false;
  }, [central]);
  useEffect(() => {
    const cy = engine.current;
    if (!cy) return;
    // Keep the viewport during display filters and name enrichment; a new tree fits once.
    cy.batch(() => {
      const keep = new Set([...graph.nodes, ...graph.edges].map((e) => e.id));
      cy.elements()
        .filter((e) => !keep.has(e.id()))
        .remove();
      cy.add(graphElements(graph).filter((e) => !cy.hasElementWithId(e.data.id)));
      for (const node of graph.nodes) {
        const element = cy.getElementById(node.id);
        if (element.position('x') !== node.x || element.position('y') !== node.y)
          element.position({ x: node.x, y: node.y });
      }
    });
    if (pendingCenter.current && cy.hasElementWithId(central)) {
      pendingCenter.current = false;
      center(central);
    }
    if (!initialized.current && graph.nodes.length) {
      if (graph.nodes.length > 40 && cy.getElementById(central).length) {
        center(central);
      } else fit(cy, graph);
      home.current = { pan: { ...cy.pan() }, zoom: cy.zoom() };
      initialized.current = true;
    }
  }, [graph, central]);
  useEffect(() => {
    const cy = engine.current;
    if (!cy) return;
    plot.current?.update(graph, selected, folds, detail, edgeId);
    cy.nodes().unselect();
    if (selected) {
      const node = cy.getElementById(selected);
      node.select();
    }
  }, [graph, selected, folds, detail, edgeId]);
  useEffect(() => {
    const cy = engine.current;
    if (!cy || !selected || !focusRequest) return;
    const node = cy.getElementById(selected);
    if (node.length) {
      center(selected);
    }
  }, [focusRequest]);
  function zoom(factor: number) {
    const cy = engine.current;
    if (cy) zoomAt(cy, { x: cy.width() / 2, y: cy.height() / 2 }, factor);
  }
  function center(id: string) {
    const cy = engine.current;
    if (!cy || !cy.hasElementWithId(id)) return;
    const p = cy.getElementById(id).position();
    cy.viewport({ zoom: 1, pan: { x: cy.width() / 2 - p.x, y: cy.height() / 2 - p.y } });
  }
  return (
    <section className="tree-stage" aria-label="Графическое дерево">
      <div className="tree-toolbar" role="group" aria-label="Навигация по дереву">
        <button onClick={() => zoom(1.4)} aria-label="Увеличить дерево">
          ＋
        </button>
        <button onClick={() => zoom(1 / 1.4)} aria-label="Уменьшить дерево">
          −
        </button>
        <button onClick={() => engine.current && fit(engine.current, graph)}>Вписать дерево</button>
        <button
          onClick={() => {
            const cy = engine.current;
            if (cy) zoom(1 / cy.zoom());
          }}
        >
          100%
        </button>
        <button
          onClick={() => {
            if (home.current) engine.current?.viewport(home.current);
          }}
        >
          К началу
        </button>
        <button
          onClick={async () => {
            try {
              if (document.fullscreenElement) await document.exitFullscreen();
              else
                await (container.current!.closest('.tree-layout') ??
                  container.current!.closest('.tree-stage'))!.requestFullscreen();
            } catch {
              setError('Полноэкранный режим недоступен в этом браузере.');
            }
          }}
        >
          Во весь экран
        </button>
        <button
          disabled={!central}
          onClick={() => {
            const cy = engine.current;
            if (cy) {
              pendingCenter.current = !cy.hasElementWithId(central);
              onSelect(central);
              if (!pendingCenter.current) center(central);
            }
          }}
        >
          К центральной персоне
        </button>
        <button
          onClick={() => engine.current?.panBy({ x: 100, y: 0 })}
          aria-label="Переместить дерево вправо"
        >
          →
        </button>
        <button
          onClick={() => engine.current?.panBy({ x: -100, y: 0 })}
          aria-label="Переместить дерево влево"
        >
          ←
        </button>
        <button
          onClick={() => engine.current?.panBy({ x: 0, y: 100 })}
          aria-label="Переместить дерево вниз"
        >
          ↓
        </button>
        <button
          onClick={() => engine.current?.panBy({ x: 0, y: -100 })}
          aria-label="Переместить дерево вверх"
        >
          ↑
        </button>
      </div>
      <div className="tree-plot">
        <div
          ref={container}
          tabIndex={0}
          onKeyDown={(event) => {
            const cy = engine.current;
            if (!cy) return;
            const delta: Record<string, { x: number; y: number }> = {
              ArrowRight: { x: 100, y: 0 },
              ArrowLeft: { x: -100, y: 0 },
              ArrowDown: { x: 0, y: 100 },
              ArrowUp: { x: 0, y: -100 },
            };
            if (delta[event.key]) {
              event.preventDefault();
              cy.panBy(delta[event.key]);
            } else if (event.key === '+' || event.key === '=') {
              event.preventDefault();
              zoom(1.4);
            } else if (event.key === '-') {
              event.preventDefault();
              zoom(1 / 1.4);
            } else if (event.key === 'Home') {
              event.preventDefault();
              fit(cy, graph);
            }
          }}
          className="tree-canvas"
          role="img"
          aria-label={`Генеалогический граф: ${graph.nodes.length} участников, ${graph.edges.length} связей`}
          aria-describedby="tree-help"
        />
        <canvas
          className="tree-mini"
          ref={mini}
          width={280}
          height={156}
          aria-label="Мини-карта дерева"
        />
      </div>
      {error && <p role="alert">{error}</p>}
      <p id="tree-help" className="muted">
        Клавиатура: стрелки — перемещение, +/− — масштаб, Home — вписать дерево. Колесо мыши или
        жест — масштаб; перетаскивание фона — перемещение. Выберите узел или участника в списке.
        Стрелки на связях направлены от родителя к ребёнку.
      </p>
    </section>
  );
}
