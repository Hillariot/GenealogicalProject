import { useEffect, useRef, useState } from 'react';
import type { Core } from 'cytoscape';
import type { TreeGraph } from './graph';
import { createTreeRenderer, graphElements } from './renderer';

export function TreeCanvas({
  graph,
  selected,
  central,
  focusRequest,
  onSelect,
  onEdge,
}: {
  graph: TreeGraph;
  selected: string | null;
  central: string;
  focusRequest: number;
  onSelect: (id: string) => void;
  onEdge: (id: string) => void;
}) {
  const container = useRef<HTMLDivElement>(null);
  const engine = useRef<Core | null>(null);
  const callbacks = useRef({ onSelect, onEdge });
  const [error, setError] = useState('');
  const initialized = useRef(false);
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
      engine.current?.destroy();
      engine.current = null;
      initialized.current = false;
    };
  }, []);
  useEffect(() => {
    initialized.current = false;
  }, [central]);
  useEffect(() => {
    const cy = engine.current;
    if (!cy) return;
    // Keep the viewport during display filters and name enrichment; a new tree fits once.
    cy.batch(() => {
      cy.elements().remove();
      cy.add(graphElements(graph));
    });
    if (!initialized.current && graph.nodes.length) {
      if (graph.nodes.length > 40 && cy.getElementById(central).length) {
        cy.zoom(1);
        cy.center(cy.getElementById(central));
      } else cy.fit(undefined, 35);
      initialized.current = true;
    }
  }, [graph, central]);
  useEffect(() => {
    const cy = engine.current;
    if (!cy) return;
    cy.elements().removeClass('tree-muted');
    cy.nodes().unselect();
    if (selected) {
      const node = cy.getElementById(selected);
      node.select();
    }
  }, [graph, selected]);
  useEffect(() => {
    const cy = engine.current;
    if (!cy || !selected || !focusRequest) return;
    const node = cy.getElementById(selected);
    if (node.length) {
      cy.zoom(1);
      cy.center(node);
    }
  }, [focusRequest]);
  function zoom(factor: number) {
    const cy = engine.current;
    if (cy)
      cy.zoom({
        level: Math.max(cy.minZoom(), Math.min(cy.maxZoom(), cy.zoom() * factor)),
        renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 },
      });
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
        <button onClick={() => engine.current?.fit(undefined, 35)}>Вписать дерево</button>
        <button
          onClick={() => {
            const cy = engine.current;
            if (cy) {
              onSelect(central);
              cy.zoom(1);
              cy.center(cy.getElementById(central));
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
            cy.fit(undefined, 35);
          }
        }}
        className="tree-canvas"
        role="img"
        aria-label={`Генеалогический граф: ${graph.nodes.length} участников, ${graph.edges.length} связей`}
        aria-describedby="tree-help"
      />
      {error && <p role="alert">{error}</p>}
      <p id="tree-help" className="muted">
        Клавиатура: стрелки — перемещение, +/− — масштаб, Home — вписать дерево. Колесо мыши или
        жест — масштаб; перетаскивание фона — перемещение. Выберите узел или участника в списке.
        Стрелки на связях направлены от родителя к ребёнку.
      </p>
    </section>
  );
}
