import type { Relation } from '../api/types';

import type { MentionCard } from '../api/types';
import {
  relationTypes,
  relationStatuses,
  participantLabel,
  hasContradictions,
} from '../relationships/presentation';
import { personName, factValues } from '../persons/catalogue';
export const typeLabels: Record<string, string> = relationTypes;
export const statusLabels = relationStatuses;
export type TreeNode = {
  id: string;
  endpoint: string | null;
  label: string;
  missing: boolean;
  summary?: string;
  central?: boolean;
  x: number;
  y: number;
  level: number;
};
export type TreeEdge = {
  id: string;
  relationId: string;
  source: string;
  target: string;
  type: string;
  status: Relation['status'];
  stale: boolean;
  directed: boolean;
  conflict: boolean;
  contradictory: boolean;
  confidence: number | null;
};
export type TreeGraph = {
  nodes: TreeNode[];
  edges: TreeEdge[];
  conflicts: number;
  missing: number;
};
export type TreeOptions = {
  proposed: boolean;
  rejected: boolean;
  lowConfidence?: boolean;
  threshold?: number;
  center?: MentionCard;
  detail?: MentionCard;
  people?: MentionCard[];
};
// This is a display projection only. Identity, direction and parallel hypotheses are preserved.
export function buildGraph(rows: Relation[], options: TreeOptions): TreeGraph {
  const nodes = new Map<string, TreeNode>();
  const edges: TreeEdge[] = [];
  const seen = new Set<string>();
  for (const row of rows) {
    if (
      seen.has(row.id) ||
      (row.status === 'proposed' &&
        (!options.proposed ||
          (options.lowConfidence === false &&
            row.confidence_percent !== null &&
            row.confidence_percent < (options.threshold ?? 35)))) ||
      (row.status === 'rejected' && !options.rejected)
    )
      continue;
    seen.add(row.id);
    const ends = (
      [
        ['source_endpoint', 'subject'],
        ['target_endpoint', 'object'],
      ] as const
    ).map(([key, side]) => {
      const endpoint = row[key]?.trim() ? row[key] : null;
      const id = endpoint === null ? `missing:${row.id}:${side}` : `n:${endpoint}`;
      const label = participantLabel(row, side === 'subject' ? 'source' : 'target');
      const previous = nodes.get(id);
      if (!previous)
        nodes.set(id, {
          id,
          endpoint,
          label: label || 'Имя не указано',
          missing: endpoint === null,
          x: 0,
          y: 0,
          level: 0,
        });
      else if (label && previous.label === 'Имя не указано') previous.label = label;
      return id;
    });
    edges.push({
      id: `e:${row.id}`,
      relationId: row.id,
      source: ends[0],
      target: ends[1],
      type: row.type,
      status: row.status,
      stale: row.freshness === 'stale' || row.reviewed_evidence_current === false,
      directed: row.direction !== 'symmetric',
      conflict: false,
      contradictory: hasContradictions(row),
      confidence: row.confidence_percent,
    });
  }

  for (const person of [...(options.people || []), options.center, options.detail]) {
    if (!person) continue;
    const id = 'n:' + person.mention_id;
    let node = nodes.get(id);
    if (!node && person === options.center) {
      node = {
        id,
        endpoint: person.mention_id,
        label: personName(person),
        missing: false,
        x: 0,
        y: 0,
        level: 0,
      };
      nodes.set(id, node);
    }
    if (node) {
      node.label = personName(person);
      node.summary = factValues(person, ['birth_date', 'death_date', 'birth_place', 'residence']);
      node.central = person.mention_id === options.center?.mention_id;
    }
  }

  // Spouses and siblings occupy the same display generation. Rejected edges never constrain layout.
  const parents = new Map([...nodes.keys()].map((id) => [id, id]));
  function root(id: string): string {
    let current = id;
    while (parents.get(current) !== current) current = parents.get(current)!;
    while (id !== current) {
      const next = parents.get(id)!;
      parents.set(id, current);
      id = next;
    }
    return current;
  }
  for (const edge of edges)
    if (!edge.directed && edge.status !== 'rejected')
      parents.set(root(edge.target), root(edge.source));
  const forward = new Map<string, Set<string>>();
  const reverse = new Map<string, Set<string>>();
  for (const id of nodes.keys()) {
    forward.set(root(id), new Set());
    reverse.set(root(id), new Set());
  }
  for (const edge of edges)
    if (edge.directed && edge.status !== 'rejected') {
      const a = root(edge.source),
        b = root(edge.target);
      forward.get(a)!.add(b);
      reverse.get(b)!.add(a);
    }

  // Iterative Kosaraju: finite even for 1000-generation chains, self loops and cycles.
  const visited = new Set<string>();
  const order: string[] = [];
  for (const start of forward.keys()) {
    if (visited.has(start)) continue;
    visited.add(start);
    const stack: [string, Iterator<string>][] = [[start, forward.get(start)!.values()]];
    while (stack.length) {
      const [id, iterator] = stack[stack.length - 1];
      const next = iterator.next();
      if (next.done) {
        order.push(id);
        stack.pop();
        continue;
      }
      if (!visited.has(next.value)) {
        visited.add(next.value);
        stack.push([next.value, forward.get(next.value)!.values()]);
      }
    }
  }
  const component = new Map<string, number>();
  let count = 0;
  for (const start of order.reverse()) {
    if (component.has(start)) continue;
    component.set(start, count);
    const stack = [start];
    while (stack.length)
      for (const next of reverse.get(stack.pop()!)!)
        if (!component.has(next)) {
          component.set(next, count);
          stack.push(next);
        }
    count++;
  }
  const outgoing = Array.from({ length: count }, () => new Set<number>());
  const indegree = new Array<number>(count).fill(0);
  const levels = new Array<number>(count).fill(0);
  for (const [a, targets] of forward)
    for (const b of targets) {
      const source = component.get(a)!,
        target = component.get(b)!;
      if (source !== target && !outgoing[source].has(target)) {
        outgoing[source].add(target);
        indegree[target]++;
      }
    }
  const queue = indegree.flatMap((n, i) => (n === 0 ? [i] : []));
  for (let cursor = 0; cursor < queue.length; cursor++)
    for (const next of outgoing[queue[cursor]]) {
      levels[next] = Math.max(levels[next], levels[queue[cursor]] + 1);
      if (--indegree[next] === 0) queue.push(next);
    }
  const groups = new Map<string, TreeNode[]>();
  for (const node of nodes.values()) {
    const group = root(node.id);
    node.level = levels[component.get(group)!];
    const members = groups.get(group) || [];
    members.push(node);
    groups.set(group, members);
  }
  const columns = new Map<number, number>();
  for (const members of groups.values()) {
    for (const node of members) {
      const column = columns.get(node.level) || 0;
      node.x = column * 220;
      node.y = node.level * 210;
      columns.set(node.level, column + 1);
    }
  }
  for (const node of nodes.values()) node.x -= ((columns.get(node.level) || 1) - 1) * 110;
  // Place each family above its children, working from leaves toward ancestors.
  // Minimum spacing keeps unrelated people distinct without long diagonal fans.
  const children = new Map<string, TreeNode[]>();
  for (const edge of edges) {
    const parent = nodes.get(edge.source)!,
      child = nodes.get(edge.target)!;
    if (!edge.directed || edge.status === 'rejected' || child.level <= parent.level) continue;
    const group = root(parent.id);
    const list = children.get(group) || [];
    list.push(child);
    children.set(group, list);
  }
  const bands = new Map<number, { members: TreeNode[]; children: TreeNode[] }[]>();
  for (const [id, members] of groups) {
    const band = bands.get(members[0].level) || [];
    band.push({ members, children: children.get(id) || [] });
    bands.set(members[0].level, band);
  }
  for (const level of [...bands.keys()].sort((a, b) => b - a)) {
    const families = bands
      .get(level)!
      .map((group) => {
        const anchors = group.children.length ? group.children : group.members;
        return {
          ...group,
          center: anchors.reduce((sum, node) => sum + node.x, 0) / anchors.length,
        };
      })
      .sort((a, b) => a.center - b.center);
    let end = -Infinity;
    for (const family of families) {
      const left = Math.max(end + 220, family.center - (family.members.length - 1) * 110);
      family.members.forEach((node, index) => {
        node.x = left + index * 220;
      });
      end = left + (family.members.length - 1) * 220;
    }
  }
  for (const edge of edges)
    edge.conflict =
      edge.directed &&
      edge.status !== 'rejected' &&
      nodes.get(edge.target)!.level <= nodes.get(edge.source)!.level;
  return {
    nodes: [...nodes.values()],
    edges,
    conflicts: edges.filter((edge) => edge.conflict).length,
    missing: [...nodes.values()].filter((node) => node.missing).length,
  };
}

// A bounded connected window; the original graph stays intact and any hidden node can be focused.
export function graphWindow(graph: TreeGraph, focus: string | null, limit = 1000): TreeGraph {
  if (graph.nodes.length <= limit) return graph;
  const neighbours = new Map(graph.nodes.map((node) => [node.id, [] as string[]]));
  for (const edge of graph.edges) {
    neighbours.get(edge.source)!.push(edge.target);
    neighbours.get(edge.target)!.push(edge.source);
  }
  const selected = new Set<string>();
  const starts = [focus, ...graph.nodes.map((node) => node.id)].filter((id): id is string => !!id);
  for (const start of starts) {
    if (selected.size >= limit) break;
    if (selected.has(start) || !neighbours.has(start)) continue;
    const queue = [start];
    selected.add(start);
    for (let i = 0; i < queue.length && selected.size < limit; i++) {
      for (const next of neighbours.get(queue[i])!) {
        if (selected.size >= limit) break;
        if (!selected.has(next)) {
          selected.add(next);
          queue.push(next);
        }
      }
    }
  }
  return {
    ...graph,
    nodes: graph.nodes.filter((node) => selected.has(node.id)),
    edges: graph.edges.filter((edge) => selected.has(edge.source) && selected.has(edge.target)),
  };
}
