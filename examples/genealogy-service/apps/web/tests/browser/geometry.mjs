import { mode, plugins } from './baseline.mjs';
import { build } from 'esbuild';
import { writeFileSync, mkdirSync } from 'node:fs';
import { createRequire } from 'node:module';
import assert from 'node:assert/strict';
const result = await build({
  plugins,
  stdin: {
    contents: "export * from './src/tree/graph'; export * from './tests/families'",
    resolveDir: process.cwd(),
  },
  bundle: true,
  format: 'cjs',
  platform: 'node',
  write: false,
});
const lib = {};
new Function('module', 'require', result.outputFiles[0].text)(lib, createRequire(import.meta.url));
const { buildGraph, family, sizes, shapes } = lib.exports;
const pt = (x, y) => ({ x, y });
function hit(a, b, c, d) {
  const cross = (a, b, c) => (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x);
  return cross(a, b, c) * cross(a, b, d) < 0 && cross(c, d, a) * cross(c, d, b) < 0;
}
function inside(a, b, n) {
  let lo = 0,
    hi = 1;
  for (const [key, r] of [
    ['x', 92],
    ['y', 42],
  ]) {
    const v = b[key] - a[key],
      p = n[key] - a[key];
    if (!v) {
      if (Math.abs(p) >= r) return false;
      continue;
    }
    lo = Math.max(lo, p / v - r / Math.abs(v));
    hi = Math.min(hi, p / v + r / Math.abs(v));
  }
  return lo < hi;
}
export function metrics({ nodes, edges }) {
  const map = new Map(nodes.map((n) => [n.id, n]));
  let left = Infinity,
    top = Infinity,
    right = -Infinity,
    bottom = -Infinity,
    overlap = 0,
    through = 0,
    length = 0;
  const bounds = ({ x, y }, w = 0, h = 0) => {
    left = Math.min(left, x - w);
    right = Math.max(right, x + w);
    top = Math.min(top, y - h);
    bottom = Math.max(bottom, y + h);
  };
  nodes.forEach((a, i) => {
    bounds(a, 92, 42);
    for (let j = 0; j < i; j++)
      if (Math.abs(a.x - nodes[j].x) < 184 && Math.abs(a.y - nodes[j].y) < 84) overlap++;
  });
  const segments = new Map();
  for (const edge of edges) {
    const a = map.get(edge.source),
      b = map.get(edge.target);
    const clip = (p, q) => {
      const x = q.x - p.x,
        y = q.y - p.y,
        t = Math.min(92 / Math.abs(x), 42 / Math.abs(y));
      return pt(p.x + x * t, p.y + y * t);
    };
    const points = edge.path || [clip(a, b), clip(b, a)];
    const hits = new Set();
    for (let i = 1; i < points.length; i++) {
      const p = points[i - 1],
        q = points[i];
      bounds(p);
      bounds(q);
      if (p.x === q.x && p.y === q.y) continue;
      length += Math.hypot(q.x - p.x, q.y - p.y);
      for (const n of nodes) if (n !== a && n !== b && inside(p, q, n)) hits.add(n);
      const key = [p.x + ',' + p.y, q.x + ',' + q.y].sort().join('/');
      segments.set(key, { p, q, min: Math.min(p.x, q.x), max: Math.max(p.x, q.x) });
    }
    through += hits.size;
  }
  const list = [...segments.values()].sort((a, b) => a.min - b.min),
    points = new Set();
  for (let i = 0; i < list.length; i++) {
    const { p: a, q: b, max } = list[i];
    for (let j = i + 1; j < list.length && list[j].min <= max; j++) {
      const { p: c, q: d } = list[j];
      if (!hit(a, b, c, d)) continue;
      const x = b.x - a.x,
        y = b.y - a.y,
        u = d.x - c.x,
        v = d.y - c.y,
        t = ((c.x - a.x) * v - (c.y - a.y) * u) / (x * v - y * u);
      points.add((a.x + x * t).toFixed(4) + ',' + (a.y + y * t).toFixed(4));
    }
  }
  const width = right - left,
    height = bottom - top;
  return {
    nodes: nodes.length,
    edges: edges.length,
    cross: points.size,
    overlap,
    through,
    length: Math.round(length),
    avg: Math.round(length / edges.length),
    width,
    height,
    area: width * height,
  };
}
const out = [];
for (const shape of shapes)
  for (const n of sizes) {
    const rows = family(n, shape),
      times = [];
    let graph;
    for (let i = 0; i < 26; i++) {
      const start = performance.now();
      graph = buildGraph(rows, { proposed: true, rejected: false });
      if (i) times.push(performance.now() - start);
    }
    times.sort((a, b) => a - b);
    const data = { shape, ...metrics(graph), median: times[12], p95: times[23] };
    assert.equal(data.nodes, n);
    assert.equal(data.edges, rows.length);
    if (mode !== 'before') {
      assert.equal(data.overlap, 0);
      assert.equal(data.through, 0);
      assert.deepEqual(graph, buildGraph(rows.reverse(), { proposed: true, rejected: false }));
    }
    out.push(data);
    console.log(shape, n, data.cross, data.through, data.area, data.median.toFixed(2));
  }
mkdirSync('graph-report', { recursive: true });
writeFileSync('graph-report/' + mode + '.json', JSON.stringify(out, null, 2));
