import type { TreeGraph, TreeEdge } from './graph';
export type Direction = 'up' | 'down';
export type Mode = Direction | 'both' | 'family' | 'overview';
export type Folds = { anchor: string; up: Set<string>; down: Set<string>; solo?: string };
export function openBranches(anchor = ''): Folds {
  return { anchor, up: new Set(), down: new Set() };
}
type Link = { id: string; edge: TreeEdge; dir: Direction | 'side' };
export function neighbours(graph: TreeGraph) {
  const index = new Map(graph.nodes.map((n) => [n.id, [] as Link[]]));
  for (const edge of graph.edges) {
    index.get(edge.source)!.push({ id: edge.target, edge, dir: edge.directed ? 'down' : 'side' });
    index.get(edge.target)!.push({ id: edge.source, edge, dir: edge.directed ? 'up' : 'side' });
  }
  return index;
}
type Index = ReturnType<typeof neighbours>;
function trace(index: Index, start: string, dir: Direction, limit = Infinity) {
  const distances = new Map([[start, 0]]),
    edges = new Set<string>();
  for (const [id, d] of distances) {
    if (d >= limit) continue;
    for (const link of index.get(id) ?? []) {
      if (link.dir !== dir || link.edge.status === 'rejected') continue;
      edges.add(link.edge.id);
      if (!distances.has(link.id)) distances.set(link.id, d + 1);
    }
  }
  return { distances, edges };
}
function subset(graph: TreeGraph, ids: Set<string>, cut = new Set<string>()): TreeGraph {
  return {
    ...graph,
    nodes: graph.nodes.filter((n) => ids.has(n.id)),
    edges: graph.edges.filter((e) => ids.has(e.source) && ids.has(e.target) && !cut.has(e.id)),
  };
}
export function scope(graph: TreeGraph, root: string, mode: Mode, up: number, down: number) {
  if (mode === 'overview' || mode === 'family') return graph;
  const index = neighbours(graph),
    ids = new Set([root]);
  for (const dir of ['up', 'down'] as const)
    if (mode === 'both' || mode === dir)
      for (const id of trace(
        index,
        root,
        dir,
        (dir === 'up' ? up : down) || Infinity,
      ).distances.keys())
        ids.add(id);
  return subset(graph, ids);
}
export function highlight(graph: TreeGraph, selected: string) {
  const index = neighbours(graph),
    nodes = new Map<string, string>(),
    edges = new Set<string>();
  for (const dir of ['up', 'down'] as const) {
    const path = trace(index, selected, dir);
    for (const [id, d] of path.distances) if (d) nodes.set(id, dir + (d === 1 ? 'Direct' : ''));
    for (const id of path.edges) edges.add(id);
  }
  for (const link of index.get(selected) ?? []) {
    edges.add(link.edge.id);
    if (link.edge.status !== 'rejected' && link.dir === 'side') nodes.set(link.id, link.edge.type);
  }
  nodes.set(selected, 'selected');
  return { nodes, edges };
}
function cuts(index: Index, folds: Folds) {
  const cut = new Set<string>();
  for (const dir of ['up', 'down'] as const)
    for (const id of folds[dir])
      for (const link of index.get(id) ?? []) if (link.dir === dir) cut.add(link.edge.id);
  return cut;
}
// Traverse each component from its own anchor, ignoring only closed links.
// A surviving alternative route keeps the shared person and its open links.
export function fold(graph: TreeGraph, folds: Folds) {
  if (folds.solo && graph.nodes.some((n) => n.id === folds.solo))
    return subset(graph, new Set([folds.solo]), new Set(graph.edges.map((e) => e.id)));
  if (!folds.up.size && !folds.down.size) return graph;
  const index = neighbours(graph),
    cut = cuts(index, folds);
  const seen = new Set<string>(),
    shown = new Set<string>();
  for (const start of [folds.anchor, ...folds.up, ...folds.down, ...index.keys()]) {
    if (!index.has(start) || seen.has(start)) continue;
    for (const [visited, skip] of [
      [seen, false],
      [shown, true],
    ] as const) {
      const queue = [start];
      visited.add(start);
      for (const id of queue)
        for (const link of index.get(id)!) {
          if (visited.has(link.id) || (skip && cut.has(link.edge.id))) continue;
          visited.add(link.id);
          queue.push(link.id);
        }
    }
  }
  return subset(graph, shown, cut);
}
export function reveal(graph: TreeGraph, folds: Folds, target: string) {
  const index = neighbours(graph),
    previous = new Map<string, Link>();
  const queue = [target],
    seen = new Set(queue);
  const shown = new Set(fold(graph, folds).nodes.map((n) => n.id));
  const next = { anchor: folds.anchor, up: new Set(folds.up), down: new Set(folds.down) };
  for (let id of queue) {
    if (shown.has(id)) {
      while (id !== target) {
        const link = previous.get(id)!;
        if (link.edge.directed) {
          next.up.delete(link.edge.target);
          next.down.delete(link.edge.source);
        }
        id = link.id;
      }
      return next;
    }
    for (const link of index.get(id) ?? [])
      if (!seen.has(link.id)) {
        seen.add(link.id);
        queue.push(link.id);
        previous.set(link.id, { ...link, id });
      }
  }
  return openBranches();
}
