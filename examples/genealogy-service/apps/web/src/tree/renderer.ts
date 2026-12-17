import cytoscape from 'cytoscape';
import type { Core, StylesheetJson } from 'cytoscape';
import { typeLabels, type TreeGraph } from './graph';

export const treeStyle: StylesheetJson = [
  {
    selector: 'node',
    style: {
      shape: 'round-rectangle',
      width: 184,
      height: 84,
      label: 'data(label)',
      'background-color': '#fffef9',
      'border-color': '#637c68',
      'border-width': 1.5,
      color: '#263a33',
      'font-size': 13,
      'text-valign': 'center',
      'text-halign': 'center',
      'text-wrap': 'wrap',
      'text-max-width': '166px',
      'min-zoomed-font-size': 8,
    },
  },
  {
    selector: 'node[central]',
    style: { 'border-width': 3, 'background-color': '#e1eddf', 'font-weight': 'bold' },
  },
  { selector: 'node[missing]', style: { 'border-style': 'dashed', 'background-color': '#f6eadc' } },
  {
    selector: 'node:selected',
    style: { 'border-width': 4, 'border-color': '#264f3e', 'background-color': '#e1eddf' },
  },
  {
    selector: 'edge',
    style: {
      width: 2,
      'curve-style': 'bezier',
      'line-color': '#466e58',
      'target-arrow-color': '#466e58',
      'target-arrow-shape': 'none',
      label: 'data(label)',
      'font-size': 10,
      'text-rotation': 'autorotate',
      'text-wrap': 'wrap',
      'text-max-width': '124px',
      'text-background-color': '#f6f5ef',
      'text-background-opacity': 0.9,
      'text-background-padding': '2px',
      'min-zoomed-font-size': 8,
    },
  },
  { selector: 'edge[directed]', style: { 'target-arrow-shape': 'triangle' } },
  { selector: 'edge[type = "spouse"]', style: { 'line-color': '#8a5e8f', 'line-style': 'solid' } },
  { selector: 'edge[type = "sibling"]', style: { 'line-color': '#4b738e' } },
  {
    selector: 'edge[status = "proposed"]',
    style: { 'line-style': 'dashed', 'line-color': '#96752e', 'target-arrow-color': '#96752e' },
  },
  {
    selector: 'edge[status = "rejected"]',
    style: { 'line-style': 'dotted', 'line-color': '#ad4d4d', 'target-arrow-color': '#ad4d4d' },
  },
  { selector: 'edge[stale]', style: { opacity: 0.55 } },
  {
    selector: 'edge[conflict], edge[contradictory]',
    style: { width: 3, 'line-color': '#bc5338', 'target-arrow-color': '#bc5338' },
  },
  { selector: 'node.tree-muted', style: { opacity: 0.3 } },
  { selector: 'edge.tree-muted', style: { opacity: 0.04, 'text-opacity': 0 } },
];

export function graphElements(graph: TreeGraph) {
  return [
    ...graph.nodes.map((node) => ({
      data: {
        id: node.id,
        label: [
          node.central ? 'В центре дерева' : '',
          node.label.length > 60 ? node.label.slice(0, 59) + '…' : node.label,
          node.summary && node.summary.length > 40
            ? node.summary.slice(0, 39) + '…'
            : node.summary || '',
        ]
          .filter(Boolean)
          .join('\n'),
        central: node.central ? true : undefined,
        endpoint: node.endpoint,
        ...(node.missing ? { missing: true } : {}),
      },
      position: { x: node.x, y: node.y },
    })),
    ...graph.edges.map((edge) => ({
      data: {
        ...edge,
        // Cytoscape's [field] tests presence, not boolean truth.
        directed: edge.directed ? true : undefined,
        stale: edge.stale ? true : undefined,
        conflict: edge.conflict ? true : undefined,
        label: [
          edge.contradictory ? '! Противоречия' : '',
          edge.conflict ? '! Структура' : '',
          typeLabels[edge.type] || edge.type,
          edge.stale ? 'Устаревшие сведения' : '',
        ]
          .filter(Boolean)
          .join('\n'),
        contradictory: edge.contradictory ? true : undefined,
      },
    })),
  ];
}
export function createTreeRenderer(
  container: HTMLElement,
  select: (id: string) => void,
  selectEdge: (id: string) => void,
): Core {
  const cy = cytoscape({
    container,
    elements: [],
    style: treeStyle,
    layout: { name: 'preset' },
    minZoom: 0.002,
    maxZoom: 3,
    boxSelectionEnabled: false,
    autoungrabify: true,
    selectionType: 'single',
    hideEdgesOnViewport: false,
    textureOnViewport: true,
    pixelRatio: 1,
  });
  cy.on('tap', 'node', (event) => select(event.target.id()));
  cy.on('tap', 'edge', (event) => selectEdge(event.target.data('relationId')));
  return cy;
}
