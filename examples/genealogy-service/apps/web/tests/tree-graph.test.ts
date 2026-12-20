import { expect, it } from 'vitest';
import cytoscape from 'cytoscape';
import { buildGraph, graphWindow } from '../src/tree/graph';
import { graphElements, treeStyle } from '../src/tree/renderer';
import { relation } from './tree-fixtures';
const options = { proposed: true, rejected: false };
it('preserves identity, all relation types, multiple spouses and parallel alternatives', () => {
  const graph = buildGraph(
    [
      relation('parent', 'p', 'c', { status: 'confirmed' }),
      relation('alternative', 'p', 'c'),
      relation('adopt', 'a', 'c', {
        type: 'adoptive_parent',
        direction: 'adoptive_parent_to_child',
      }),
      relation('spouse1', 'p', 's', { type: 'spouse', direction: 'symmetric' }),
      relation('spouse2', 'p', 's2', { type: 'spouse', direction: 'symmetric' }),
      relation('sibling', 'c', 'sib', { type: 'sibling', direction: 'symmetric' }),
      relation('same-name', 'unrelated', 'other', { result: { subject: { label: 'Имя p' } } }),
    ],
    options,
  );
  expect(graph.edges).toHaveLength(7);
  expect(new Set(graph.edges.map((e) => e.type)).size).toBe(4);
  expect(graph.nodes.filter((n) => n.label === 'Имя p')).toHaveLength(2);
  const node = (id: string) => graph.nodes.find((n) => n.endpoint === id)!;
  expect(node('p').level).toBe(node('s').level);
  expect(node('c').level).toBe(node('p').level + 1);
  expect(node('c').level).toBe(node('sib').level);
});
it('handles cycles, self loops, missing endpoints and disconnected data without dropping edges', () => {
  const graph = buildGraph(
    [
      relation('ab', 'a', 'b'),
      relation('bc', 'b', 'c'),
      relation('ca', 'c', 'a'),
      relation('self', 'd', 'd'),
      relation('missing', '', 'x'),
      relation('disconnected', 'y', 'z'),
      relation('after-cycle', 'c', 'child'),
    ],
    options,
  );
  expect(graph.edges).toHaveLength(7);
  expect(graph.conflicts).toBe(4);
  expect(graph.missing).toBe(1);
  expect(graph.nodes.find((n) => n.endpoint === 'child')!.level).toBe(1);
  expect(graph.nodes.every((n) => Number.isFinite(n.x) && Number.isFinite(n.y))).toBe(true);
  expect(graph.nodes.find((n) => n.missing)!.endpoint).toBeNull();
});
it('does not mistake convergent directed paths for cycles', () => {
  const graph = buildGraph(
    [relation('ab', 'a', 'b'), relation('ac', 'a', 'c'), relation('cb', 'c', 'b')],
    options,
  );
  expect(graph.conflicts).toBe(0);
  expect(graph.nodes.find((n) => n.endpoint === 'b')!.level).toBe(2);
});
it('keeps rejected links opt-in and uses new authoritative status on each projection', () => {
  const row = relation();
  expect(buildGraph([row], options).edges[0].status).toBe('proposed');
  expect(buildGraph([{ ...row, status: 'confirmed' }], options).edges[0].status).toBe('confirmed');
  expect(buildGraph([{ ...row, status: 'rejected' }], options).edges).toHaveLength(0);
  const rejected = buildGraph([{ ...row, status: 'rejected' }], { ...options, rejected: true });
  expect(rejected.edges).toHaveLength(1);
  expect(rejected.nodes.every((n) => n.level === 0)).toBe(true);
  expect(buildGraph([row], { proposed: false, rejected: false }).nodes).toHaveLength(0);
});
it('builds, styles and updates an actual headless Cytoscape graph with 1000 connected nodes', () => {
  const rows = Array.from({ length: 999 }, (_, i) =>
    relation('r' + i, 'm' + Math.floor(i / 2), 'm' + (i + 1), {
      status: i % 2 ? 'confirmed' : 'proposed',
    }),
  );
  const graph = buildGraph(rows, options);
  const cy = cytoscape({
    headless: true,
    styleEnabled: true,
    style: treeStyle,
    elements: graphElements(graph),
    layout: { name: 'preset' },
  });
  try {
    const parent = graph.nodes.find((node) => node.endpoint === 'm299')!;
    const child = graph.nodes.find((node) => node.endpoint === 'm600')!;
    expect(Math.abs(parent.x - child.x)).toBeLessThanOrEqual(220);
    expect(cy.nodes()).toHaveLength(1000);
    expect(cy.edges()).toHaveLength(999);
    expect(cy.getElementById('e:r0').style('line-style')).toBe('dashed');
    expect(cy.getElementById('e:r1').style('line-style')).toBe('solid');
    expect(cy.getElementById('e:r0').style('target-arrow-shape')).toBe('triangle');
    expect(cy.nodes('[missing]')).toHaveLength(0);
    expect(cy.edges('[conflict]')).toHaveLength(0);
    cy.getElementById('e:r0').data('status', 'confirmed');
    expect(cy.getElementById('e:r0').style('line-style')).toBe('solid');
  } finally {
    cy.destroy();
  }
});
it('handles a 1000-generation chain and windows without losing the original graph', () => {
  const rows = Array.from({ length: 999 }, (_, i) => relation('r' + i, 'm' + i, 'm' + (i + 1)));
  const graph = buildGraph(rows, options);
  expect(graph.nodes).toHaveLength(1000);
  expect(graph.conflicts).toBe(0);
  expect(graph.nodes.find((n) => n.endpoint === 'm999')!.level).toBe(999);
  const window = graphWindow(graph, 'n:m999', 50);
  expect(window.nodes).toHaveLength(50);
  expect(window.nodes.some((n) => n.endpoint === 'm999')).toBe(true);
  expect(graph.edges).toHaveLength(999);
});

it('keeps children of different marriages and independent contradiction flags without treating confidence as review', () => {
  const rows = [
    relation('marriage-a', 'p', 's1', {
      type: 'spouse',
      direction: 'symmetric',
      status: 'confirmed',
      confidence_percent: null,
    }),
    relation('marriage-b', 'p', 's2', {
      type: 'spouse',
      direction: 'symmetric',
      status: 'confirmed',
      confidence_percent: null,
    }),
    relation('child-a', 'p', 'c1', { confidence_percent: 99, evidence: [{ contradictory: true }] }),
    relation('mother-a', 's1', 'c1'),
    relation('child-b', 'p', 'c2'),
    relation('mother-b', 's2', 'c2'),
  ];
  const graph = buildGraph(rows, options);
  expect(graph.nodes).toHaveLength(5);
  expect(graph.edges).toHaveLength(6);
  expect(graph.edges.find((edge) => edge.relationId === 'child-a')).toMatchObject({
    status: 'proposed',
    contradictory: true,
    conflict: false,
    confidence: 99,
  });
});
