import type { TreeEdge, TreeNode } from './graph';
export type Point = { x: number; y: number };
export const halfWidth = 92,
  halfHeight = 42;
const pitch = 202;
type Block = { members: TreeNode[]; up: TreeNode[]; down: TreeNode[]; goal: number };
const mean = (nodes: TreeNode[]) => nodes.reduce((sum, n) => sum + n.x, 0) / nodes.length;

function order(nodes: TreeNode[], edges: TreeEdge[], byId: Map<string, TreeNode>) {
  const spouses = new Map(nodes.map((n) => [n, [] as TreeNode[]]));
  for (const e of edges)
    if (e.type === 'spouse' && e.status !== 'rejected') {
      const a = byId.get(e.source)!,
        b = byId.get(e.target)!;
      spouses.get(a)!.push(b);
      spouses.get(b)!.push(a);
    }
  const blocks = new Map<TreeNode, Block>(),
    bands: Block[][] = [];
  for (const n of nodes) {
    if (blocks.has(n)) continue;
    const block: Block = { members: [n], up: [], down: [], goal: 0 };
    blocks.set(n, block);
    for (const member of block.members)
      for (const spouse of spouses.get(member)!)
        if (!blocks.has(spouse)) {
          blocks.set(spouse, block);
          block.members.push(spouse);
        }
    // Put the partner shared by two marriages between the other partners.
    const m = block.members;
    m.sort((a, b) => spouses.get(b)!.length - spouses.get(a)!.length);
    m.splice(Math.floor(m.length / 2), 0, m.shift()!);
    (bands[n.level] ??= []).push(block);
  }
  for (const e of edges) {
    const a = byId.get(e.source)!,
      b = byId.get(e.target)!;
    if (!e.directed || e.status === 'rejected' || a.level >= b.level) continue;
    blocks.get(a)!.down.push(b);
    blocks.get(b)!.up.push(a);
  }
  const width = Math.max(...bands.map((row) => row.reduce((sum, b) => sum + b.members.length, 0)));
  function place(row: Block[], dir?: 'up' | 'down') {
    const count = row.reduce((sum, b) => sum + b.members.length, 0);
    if (dir) {
      for (const b of row) b.goal = mean(b[dir].length ? b[dir] : b.members);
      row.sort((a, b) => a.goal - b.goal);
    }
    // Project ordered targets onto non-overlapping slots by pooling adjacent violations.
    const pools: { start: number; weight: number; sum: number }[] = [];
    let i = 0;
    for (const b of row) {
      const weight = b.members.length;
      const shift = dir ? b.goal / pitch - i - (weight - 1) / 2 : (width - count) / 2;
      const pool = { start: i, weight, sum: shift * weight };
      while (pools.length) {
        const last = pools.at(-1)!;
        if (last.sum / last.weight <= pool.sum / pool.weight) break;
        pools.pop();
        pool.start = last.start;
        pool.sum += last.sum;
        pool.weight += last.weight;
      }
      pools.push(pool);
      i += weight;
    }
    const list = row.flatMap((b) => b.members);
    for (const pool of pools) {
      const offset = Math.min(width - count, Math.max(0, pool.sum / pool.weight));
      for (let j = pool.start; j < pool.start + pool.weight; j++)
        list[j].x = Math.round((j + offset) * pitch);
    }
  }
  for (const row of bands) place(row);
  for (let pass = 0; pass < 3; pass++) {
    for (let i = 1; i < bands.length; i++) place(bands[i], 'up');
    for (let i = bands.length - 2; i >= 0; i--) place(bands[i], 'down');
  }
  return bands.map((row) => row.flatMap((b) => b.members));
}

type Run = { left: number; right: number; track: number; y: number };
function route(rows: TreeNode[][], edges: TreeEdge[], byId: Map<string, TreeNode>) {
  const channels = Array.from({ length: rows.length + 1 }, () => new Map<string, Run>());
  const routes: (() => void)[] = [];
  function reserve(index: number, a: number, b: number, key: string) {
    const channel = channels[index];
    const run = channel.get(key) ?? { left: a, right: a, track: 0, y: 0 };
    run.left = Math.min(run.left, a, b);
    run.right = Math.max(run.right, a, b);
    channel.set(key, run);
    return run;
  }
  const ports = new Map<string, Set<string>>();
  const keys = new Map<TreeEdge, string>();
  const adjacent = new Set<TreeEdge>();
  const pairs = new Set<string>();
  const side = (a: TreeNode, b: TreeNode) => (a.level < b.level ? 'below' : 'above') + a.id;
  for (const e of edges) {
    const a = byId.get(e.source)!,
      b = byId.get(e.target)!;
    const pair = JSON.stringify([a.id, b.id].sort());
    if (!e.directed && a.level === b.level && Math.abs(a.x - b.x) === pitch && !pairs.has(pair)) {
      pairs.add(pair);
      adjacent.add(e);
      continue;
    }
    // A shared line always has exactly one source and one review state.
    const key =
      e.directed && b.level === a.level + 1
        ? JSON.stringify([a.id, e.type, e.status, e.stale, e.contradictory])
        : e.id;
    keys.set(e, key);
    for (const [k, v] of [
      [side(a, b), 'from' + key],
      [side(b, a), 'to' + e.id],
    ]) {
      if (!ports.has(k)) ports.set(k, new Set());
      ports.get(k)!.add(v);
    }
  }
  const offsets = new Map<string, number>();
  for (const [id, set] of ports) {
    let i = 0;
    for (const v of set)
      offsets.set(
        JSON.stringify([id, v]),
        (i++ - (set.size - 1) / 2) * Math.min(16, 144 / set.size),
      );
  }
  const trunks = new Set<number>();
  function corridor(a: TreeNode, b: TreeNode) {
    // Find an open vertical strip in every intervening rank. Fall back to the outside.
    let x = b.x;
    const start = Math.min(a.level, b.level) + 1,
      end = Math.max(a.level, b.level);
    const step = x < (rows[start][0].x + rows[start].at(-1)!.x) / 2 ? -1 : 1;
    for (let retry = 0; retry < 16; retry++) {
      let blocked = false;
      for (let i = start; i < end; i++) {
        const row = rows[i];
        let l = 0,
          r = row.length;
        while (l < r) {
          const mid = (l + r) >> 1;
          if (row[mid].x < x - halfWidth - 4) l = mid + 1;
          else r = mid;
        }
        if (l < row.length && row[l].x <= x + halfWidth + 4) {
          x = row[l].x + step * (halfWidth + 6);
          blocked = true;
          break;
        }
      }
      if (!blocked && !trunks.has(x)) break;
      if (!blocked) x += step * 3;
      if (retry === 15) {
        x = step < 0 ? -110 : maxX + 110;
        while (trunks.has(x)) x += step * 3;
      }
    }
    trunks.add(x);
    return x;
  }
  const maxX = Math.max(...rows.map((row) => row.at(-1)!.x));
  for (const e of edges) {
    const a = byId.get(e.source)!,
      b = byId.get(e.target)!;
    if (adjacent.has(e)) {
      const dx = Math.sign(b.x - a.x) * halfWidth;
      routes.push(() => {
        e.path = [
          { x: a.x + dx, y: a.y },
          { x: b.x - dx, y: b.y },
        ];
      });
      continue;
    }
    const key = keys.get(e)!;
    const sx = a.x + offsets.get(JSON.stringify([side(a, b), 'from' + key]))!;
    const tx = b.x + offsets.get(JSON.stringify([side(b, a), 'to' + e.id]))!;
    const sign = b.level > a.level ? 1 : -1;
    const first = a.level + (sign > 0 ? 1 : 0),
      last = b.level + (sign < 0 && a.level !== b.level ? 1 : 0);
    const long = first !== last;
    const x = long ? corridor(a, b) : tx;
    const from = reserve(first, sx, x, key),
      to = long ? reserve(last, x, tx, e.id) : from;
    routes.push(() => {
      e.path = [
        { x: sx, y: a.y + sign * halfHeight },
        { x: sx, y: from.y },
        ...(long
          ? [
              { x, y: from.y },
              { x, y: to.y },
            ]
          : []),
        { x: tx, y: to.y },
        { x: tx, y: b.y + (a.level === b.level ? -1 : -sign) * halfHeight },
      ];
    });
  }
  let y = 0;
  channels.forEach((channel, i) => {
    const ends: number[] = [];
    for (const run of [...channel.values()].sort((a, b) => a.left - b.left || a.right - b.right)) {
      let track = ends.findIndex((right) => right + 5 < run.left);
      if (track < 0) track = ends.length;
      run.track = track;
      ends[track] = run.right;
    }
    const spacing = Math.min(7, 54 / Math.max(1, ends.length));
    for (const run of channel.values()) run.y = y + 20 + run.track * spacing;
    y += Math.max(56, 40 + (ends.length - 1) * spacing);
    for (const n of rows[i] ?? []) n.y = y + halfHeight;
    y += 2 * halfHeight;
  });
  for (const finish of routes) finish();
}

// Lay out weak components independently, then pack their complete routed bounds on shelves.
export function layout(byId: Map<string, TreeNode>, edges: TreeEdge[]) {
  const links = new Map([...byId.keys()].map((id) => [id, [] as TreeEdge[]]));
  for (const e of edges) {
    links.get(e.source)!.push(e);
    links.get(e.target)!.push(e);
  }
  const seen = new Set<string>(),
    parts = [];
  for (const n of byId.values()) {
    if (seen.has(n.id)) continue;
    const nodes = [n],
      relations: TreeEdge[] = [];
    seen.add(n.id);
    for (const item of nodes)
      for (const edge of links.get(item.id)!) {
        if (edge.source === item.id) relations.push(edge);
        const other = edge.source === item.id ? edge.target : edge.source;
        if (!seen.has(other)) {
          seen.add(other);
          nodes.push(byId.get(other)!);
        }
      }
    route(order(nodes, relations, byId), relations, byId);
    let left = Infinity,
      top = Infinity,
      right = -Infinity,
      bottom = -Infinity;
    function include(p: Point, w = 0, h = 0) {
      left = Math.min(left, p.x - w);
      top = Math.min(top, p.y - h);
      right = Math.max(right, p.x + w);
      bottom = Math.max(bottom, p.y + h);
    }
    for (const node of nodes) include(node, halfWidth, halfHeight);
    const points: Point[] = [...nodes];
    for (const edge of relations)
      for (const p of edge.path!) {
        include(p);
        points.push(p);
      }
    parts.push({ points, left, top, w: right - left + 40, h: bottom - top + 40 });
  }
  const limit = Math.sqrt(parts.reduce((sum, p) => sum + p.w * p.h, 0) * 1.6);
  let x = 0,
    y = 0,
    height = 0;
  for (const part of parts.sort((a, b) => b.h - a.h)) {
    if (x && x + part.w > limit) {
      x = 0;
      y += height;
      height = 0;
    }
    for (const point of part.points) {
      point.x += x - part.left;
      point.y += y - part.top;
    }
    height = Math.max(height, part.h);
    x += part.w;
  }
}
