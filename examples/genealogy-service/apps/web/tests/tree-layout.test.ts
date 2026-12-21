import cytoscape from 'cytoscape';
import { it, expect, vi } from 'vitest';
import { relation } from './tree-fixtures';
import { card } from './relationship-fixtures';
import { family, shapes } from './families';
import { buildGraph } from '../src/tree/graph';
import { fold, highlight, scope, openBranches, reveal } from '../src/tree/view';
import { detailAt, zoomAt } from '../src/tree/paint';
import { overviewSnapshot } from '../src/tree/load';
import { api } from '../src/api/client';

const options = { proposed: true, rejected: true };
it.each(shapes)('routes %s deterministically outside all unrelated cards', (shape) => {
  const rows = family(100, shape);
  const graph = buildGraph(rows, options);
  expect(graph).toEqual(buildGraph([...rows].reverse(), options));
  expect(graph.nodes).toHaveLength(100);
  expect(graph.edges.map((e) => e.relationId).sort()).toEqual(rows.map((r) => r.id).sort());
  for (const node of graph.nodes) {
    if (
      graph.nodes.some(
        (other) =>
          other !== node && Math.abs(other.x - node.x) < 184 && Math.abs(other.y - node.y) < 84,
      )
    )
      throw Error(node.id);
  }
  for (const edge of graph.edges) {
    const path = edge.path!;
    for (let i = 1; i < path.length; i++) {
      const a = path[i - 1],
        b = path[i];
      if (a.x !== b.x && a.y !== b.y) throw Error('diagonal');
      for (const n of graph.nodes)
        if (
          n.id !== edge.source &&
          n.id !== edge.target &&
          Math.max(a.x, b.x) > n.x - 92 &&
          Math.min(a.x, b.x) < n.x + 92 &&
          Math.max(a.y, b.y) > n.y - 42 &&
          Math.min(a.y, b.y) < n.y + 42
        )
          throw Error(edge.id + ' crosses ' + n.id);
    }
  }
});
const diamond = buildGraph(
  [
    relation('a', 'grand', 'left'),
    relation('b', 'grand', 'right'),
    relation('c', 'left', 'root'),
    relation('d', 'right', 'root'),
    relation('e', 'root', 'child'),
    relation('f', 'child', 'leaf'),
    relation('g', 'unrelated', 'other'),
  ],
  options,
);
const ids = (graph: typeof diamond) => graph.nodes.map((n) => n.endpoint).sort();
it('keeps alternate routes, counts shared ancestors once and reopens only a necessary path', () => {
  const folds = openBranches('n:root');
  folds.up.add('n:left');
  folds.down.add('n:root');
  expect(ids(fold(diamond, folds))).toEqual([
    'grand',
    'left',
    'other',
    'right',
    'root',
    'unrelated',
  ]);
  folds.up.add('n:right');
  expect(ids(fold(diamond, folds))).toEqual(['left', 'other', 'right', 'root', 'unrelated']);
  const next = reveal(diamond, folds, 'n:grand');
  expect(next.up.size).toBe(1);
  expect(next.down.size).toBe(1);
  expect(ids(fold(diamond, next))).toContain('grand');
  expect(ids(fold(diamond, { ...folds, solo: 'n:child' }))).toEqual(['child']);
  expect(fold(diamond, openBranches())).toBe(diamond);
});
it('limits each direction independently without moving the root', () => {
  const root = 'n:root';
  expect(ids(scope(diamond, root, 'up', 1, 0))).toEqual(['left', 'right', 'root']);
  expect(ids(scope(diamond, root, 'down', 0, 0))).toEqual(['child', 'leaf', 'root']);
  expect(ids(scope(diamond, root, 'both', 0, 1))).toEqual([
    'child',
    'grand',
    'left',
    'right',
    'root',
  ]);
  expect(highlight(diamond, root).nodes.get('n:leaf')).toBe('down');
  expect(highlight(diamond, root).nodes.get('n:left')).toBe('upDirect');
  expect(scope(diamond, root, 'both', 0, 0).nodes[0]).toBe(diamond.nodes[0]);
});
it('distinguishes co-parents, parallel evidence, self loops and absent endpoints', () => {
  const rows = [
    relation('a', 'p', 'a'),
    relation('b', 'q', 'a'),
    relation('c', 'p', 'a'),
    relation('d', 'p', 'p'),
    relation('e', '', 'a'),
    relation('f', '', 'a'),
  ];
  const graph = buildGraph(rows, options);
  expect(graph.missing).toBe(2);
  expect(graph.edges).toHaveLength(6);
  expect(graph.conflicts).toBe(1);
  expect(graph.edges[0].path).not.toEqual(graph.edges[2].path);
  expect(graph.edges.every((e) => e.path?.every((p) => Number.isFinite(p.x + p.y)))).toBe(true);
});
it('places the shared partner between two spouses and keeps both child groups', () => {
  const graph = buildGraph(family(15, 'multiple'), options);
  const x = (id: number) => graph.nodes.find((n) => n.endpoint === 'm' + id)!.x;
  expect(x(0)).toEqual((x(1) + x(2)) / 2);
  expect(Math.abs(x(3) - x(9))).toBeLessThan(Math.abs(x(3) - x(12)));
});
it('applies hysteresis near the scale thresholds', () => {
  expect(detailAt(0.56, 1)).toBe(1);
  expect(detailAt(0.56, 2)).toBe(2);
  expect(detailAt(0.1, 3)).toBe(0);
  expect(detailAt(1.3, 0)).toBe(3);
});
it('overview respects document scope, pagination and isolated records', async () => {
  const signal = new AbortController().signal;
  const catalogue = vi.spyOn(api, 'personCatalogue').mockImplementation(async (query) => {
    const offset = Number(query.get('offset'));
    return {
      items: [
        {
          ...card('m' + offset),
          catalogue: { surname: null, group: null, has_confirmed_relations: false },
        },
      ],
      limit: 1,
      offset,
      total: 3,
    };
  });
  const links = vi.spyOn(api, 'graphRelationships').mockResolvedValue({
    items: [relation()],
    limit: 100,
    offset: 0,
    total: 1,
    publication_threshold: 35,
  });
  try {
    const snapshot = await overviewSnapshot('doc-1', signal);
    expect(catalogue).toHaveBeenCalledTimes(3);
    for (const [query] of [...catalogue.mock.calls, ...links.mock.calls])
      expect(query.get('document_id')).toBe('doc-1');
    expect(
      buildGraph(snapshot.rows, { ...options, overview: true, people: snapshot.people }).nodes,
    ).toHaveLength(3);
  } finally {
    vi.restoreAllMocks();
  }
});

it('preserves the world point under the cursor across overview and card zoom', () => {
  const cy = cytoscape({ headless: true });
  try {
    cy.scratch('_treeRatio', 10);
    cy.viewport({ zoom: 0.01, pan: { x: 10, y: 15 } });
    zoomAt(cy, { x: 50, y: 35 }, 100);
    expect(cy.zoom()).toBe(1);
    expect(cy.pan()).toEqual({ x: 50 - 4000, y: 35 - 200 });
    zoomAt(cy, { x: 50, y: 35 }, 0.01);
    expect(cy.pan()).toEqual({ x: 10, y: 15 });
  } finally {
    cy.destroy();
  }
});
