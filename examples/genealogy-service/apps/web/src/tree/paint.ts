import type { Core } from 'cytoscape';
import type { TreeGraph, TreeNode, TreeEdge } from './graph';
import { halfWidth, halfHeight, type Point } from './layout';
import { highlight, type Folds } from './view';

type Detail = 0 | 1 | 2 | 3;
export function detailAt(z: number, last: Detail): Detail {
  const thresholds = [0.22, 0.56, 1.08];
  while (last < 3 && z > thresholds[last] + 0.035) last++;
  while (last > 0 && z < thresholds[last - 1] - 0.035) last--;
  return last;
}
const colors: Record<string, string> = {
  up: '#61869c',
  upDirect: '#215c88',
  down: '#669164',
  downDirect: '#26714e',
  spouse: '#8a5080',
  sibling: '#956738',
  selected: '#184b39',
};
export function bounds(graph: TreeGraph) {
  let left = Infinity,
    top = Infinity,
    right = -Infinity,
    bottom = -Infinity;
  function add(p: Point, w = 0, h = 0) {
    left = Math.min(left, p.x - w);
    top = Math.min(top, p.y - h);
    right = Math.max(right, p.x + w);
    bottom = Math.max(bottom, p.y + h);
  }
  for (const node of graph.nodes) add(node, halfWidth, halfHeight);
  for (const edge of graph.edges) for (const p of edge.path ?? []) add(p);
  return graph.nodes.length
    ? { left, top, w: right - left, h: bottom - top }
    : { left: 0, top: 0, w: 1, h: 1 };
}
// Below text scale, use spare vertical space for generations in wide pedigrees.
// Keep the inverse transform identical for navigation, picking and the minimap.
function vertical(cy: Core, z: number) {
  return Math.max(z, Math.min(0.17, z * (cy.scratch('_treeRatio') ?? 1)));
}
export function zoomAt(cy: Core, position: Point, factor: number) {
  const old = cy.zoom(),
    z = Math.max(cy.minZoom(), Math.min(cy.maxZoom(), old * factor));
  const pan = cy.pan();
  cy.viewport({
    zoom: z,
    pan: {
      x: position.x - ((position.x - pan.x) * z) / old,
      y: position.y - ((position.y - pan.y) * vertical(cy, z)) / vertical(cy, old),
    },
  });
}
export function fit(cy: Core, graph: TreeGraph) {
  const { left, top, w, h } = bounds(graph);
  const z = Math.min(1.35, (cy.width() - 44) / w, (cy.height() - 44) / h);
  if (z <= 0) {
    cy.fit(undefined, 35);
    return;
  }
  cy.scratch('_treeRatio', Math.max(1, (cy.height() - 44) / h / z));
  cy.viewport({
    zoom: z,
    pan: {
      x: cy.width() / 2 - (left + w / 2) * z,
      y: cy.height() / 2 - (top + h / 2) * vertical(cy, z),
    },
  });
}

function stroke(edge: TreeEdge) {
  return edge.conflict || edge.contradictory || edge.status === 'rejected'
    ? '#ad4736'
    : edge.type === 'spouse'
      ? '#8a5080'
      : edge.status === 'proposed'
        ? '#996b22'
        : edge.type === 'sibling'
          ? '#47779d'
          : '#3e7057';
}
export function mountPlot(cy: Core, container: HTMLElement, mini: HTMLCanvasElement) {
  const canvas = document.createElement('canvas'),
    ctx = canvas.getContext('2d')!,
    map = mini.getContext('2d')!;
  container.append(canvas);
  const layer = document.createElement('canvas');
  layer.width = mini.width;
  layer.height = mini.height;
  const base = layer.getContext('2d')!;
  let graph: TreeGraph = { nodes: [], edges: [], missing: 0, conflicts: 0 },
    selected = '',
    edgeId = '',
    folds: Folds | undefined,
    detail: TreeNode | undefined;
  let active = highlight(graph, ''),
    level: Detail = 2,
    frame = 0;
  let sy = 1,
    scale = 1,
    ox = 0,
    oy = 0;
  function refreshMap() {
    const box = bounds(graph);
    scale = Math.min((mini.width - 12) / box.w, (mini.height - 12) / box.h);
    sy = Math.min((mini.height - 12) / box.h, Math.max(scale, 0.17));
    ox = (mini.width - box.w * scale) / 2 - box.left * scale;
    oy = (mini.height - box.h * sy) / 2 - box.top * sy;
    base.clearRect(0, 0, mini.width, mini.height);
    base.fillStyle = '#748b71';
    for (const n of graph.nodes)
      base.fillRect(
        ox + (n.x - halfWidth) * scale,
        oy + (n.y - halfHeight) * sy,
        Math.max(1, 184 * sy),
        Math.max(1, 84 * sy),
      );
  }
  function draw() {
    frame = 0;
    const w = container.clientWidth,
      h = container.clientHeight,
      dpr = Math.min(2, window.devicePixelRatio || 1);
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    const z = cy.zoom(),
      pan = cy.pan();
    const zy = vertical(cy, z),
      ratio = zy / z;
    level = detailAt(z, level);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    ctx.translate(pan.x, pan.y);
    ctx.scale(z, z);
    const left = -pan.x / z,
      top = -pan.y / zy,
      right = left + w / z,
      bottom = top + h / zy;
    map.clearRect(0, 0, mini.width, mini.height);
    map.drawImage(layer, 0, 0);
    map.strokeStyle = '#174f39';
    map.fillStyle = '#41745a24';
    map.lineWidth = 2;
    const x = Math.max(1, ox + scale * left),
      y = Math.max(1, oy + sy * top);
    const mw = Math.max(3, Math.min(mini.width - 1, ox + right * scale) - x),
      mh = Math.max(3, Math.min(mini.height - 1, oy + bottom * sy) - y);
    map.fillRect(x, y, mw, mh);
    map.strokeRect(x, y, mw, mh);
    const focused = graph.edges.find((e) => e.relationId === edgeId);
    const muted = !!selected || !!focused;
    function line(e: TreeEdge, lit: boolean) {
      const path = e.path!;
      if (
        path.every((p) => p.x < left) ||
        path.every((p) => p.y < top) ||
        path.every((p) => p.x > right) ||
        path.every((p) => p.y > bottom)
      )
        return;
      ctx.globalAlpha = (muted && !lit ? 0.32 : 1) * (e.stale ? 0.6 : 1);
      ctx.strokeStyle = ctx.fillStyle = stroke(e);
      ctx.lineWidth = Math.max(0.65 / z, focused === e ? 5 : lit ? 3 : 2);
      ctx.setLineDash(
        !level ? [] : e.status === 'proposed' ? [7, 4] : e.status === 'rejected' ? [2, 4] : [],
      );
      ctx.beginPath();
      for (const [i, p] of path.entries()) {
        const endpoint = i === 0 || i === path.length - 1;
        const sign = i === 0 ? 1 : -1;
        const other = path[i + sign];
        const expand =
          !level && endpoint && other.x === p.x ? halfHeight * Math.sign(p.y - other.y) : 0;
        ctx.lineTo(p.x, (p.y + expand) * ratio);
      }
      ctx.stroke();
      const end = path.at(-1)!,
        prev = path.at(-2)!;
      if (e.directed && level) {
        const sign = Math.sign(end.y - prev.y);
        ctx.beginPath();
        ctx.moveTo(end.x, end.y);
        ctx.lineTo(end.x - 5, end.y - 10 * sign);
        ctx.lineTo(end.x + 5, end.y - 10 * sign);
        ctx.fill();
      }
      if (
        level >= 2 &&
        (e.conflict || e.contradictory || e.stale || e.type === 'adoptive_parent')
      ) {
        ctx.font = 'bold 11px Segoe UI';
        ctx.textAlign = 'left';
        ctx.fillText(
          [
            e.conflict || e.contradictory ? '!' : '',
            e.stale ? 'Устарело' : '',
            e.type === 'adoptive_parent' ? 'Приёмный' : '',
          ]
            .filter(Boolean)
            .join(' '),
          end.x + 6,
          end.y - 15 * Math.sign(end.y - prev.y),
        );
      }
    }
    const front: TreeEdge[] = [];
    for (const e of graph.edges)
      if (focused ? focused === e : active.edges.has(e.id)) front.push(e);
      else line(e, false);
    for (const e of front) line(e, true);
    ctx.setLineDash([]);
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    for (const item of graph.nodes) {
      const n = item.id === detail?.id ? detail : item;
      const { x, y, id } = n;
      if (x + 92 < left || x - 92 > right || y + 42 < top || y - 42 > bottom) continue;
      const category = active.nodes.get(id),
        chosen = id === selected;
      const lit = focused ? focused.source === id || focused.target === id : !!category;
      const accent = colors[category ?? ''] ?? (n.missing ? '#ae683d' : '#627b65');
      ctx.globalAlpha = muted && !lit ? 0.63 : 1;
      const badge =
        (folds?.up.has(id) ? '↑' : '') +
        (folds?.down.has(id) ? '↓' : '') +
        (folds?.solo === id ? '±' : '');
      if (!level) {
        ctx.fillStyle = chosen ? '#c06a28' : accent;
        ctx.beginPath();
        ctx.arc(x, y * ratio, Math.max((chosen ? 3 : 1.1) / z, chosen ? 41 : 32), 0, Math.PI * 2);
        ctx.fill();
        continue;
      }
      ctx.fillStyle = chosen ? '#214f3c' : n.missing ? '#f6eadc' : lit ? '#edf4ea' : '#fffef9';
      ctx.strokeStyle = accent;
      ctx.lineWidth = lit ? 3 : 1.5;
      ctx.beginPath();
      ctx.roundRect(x - 91, y - 41, 182, 82, 10);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = chosen ? '#fffef6' : '#223d32';
      const label = (text: string, dy: number, size: number, bold = false) => {
        ctx.font = (bold ? '600 ' : '') + size + 'px Segoe UI, sans-serif';
        let short = text;
        while (short.length > 1 && ctx.measureText(short).width > 162) short = short.slice(0, -1);
        ctx.fillText(short === text ? text : short.slice(0, -1) + '…', x, y + dy);
      };
      const name = n.label.slice(0, 110);
      if (level === 1)
        label(badge + ' ' + name.split(' ').slice(0, 2).join(' '), 0, Math.min(38, 13 / z), true);
      else {
        const words = name.split(' ');
        let first = words.shift()!;
        ctx.font = '600 15px Segoe UI';
        while (words.length && ctx.measureText(first + ' ' + words[0]).width < 158)
          first += ' ' + words.shift();
        const note = [
          badge,
          n.central ? 'В центре' : '',
          (n.dates || (!n.places ? n.summary : ''))?.slice(0, 65),
          level === 2 && n.places ? '•••' : '',
        ]
          .filter(Boolean)
          .join(' · ');
        if (level === 3 && n.places) {
          label(first, -25, 14, true);
          if (words.length) label(words.join(' '), -8, 14, true);
          if (note) label(note, 10, 12);
          label(n.places.slice(0, 70), 26, 12);
          continue;
        }
        label(first, (words.length ? -10 : 0) - (note ? 10 : 0), 15, true);
        if (words.length) label(words.join(' '), note ? 0 : 10, 15, true);
        if (note) label(note, 22, level === 3 ? 12 : 14);
      }
    }
    ctx.globalAlpha = 1;
  }
  function queue() {
    if (!frame) frame = requestAnimationFrame(draw);
  }
  const events = new AbortController(),
    signal = events.signal;
  function local(e: PointerEvent | WheelEvent) {
    const r = canvas.getBoundingClientRect();
    return { x: e.clientX - r.left, y: e.clientY - r.top };
  }
  function jump(e: PointerEvent) {
    const r = mini.getBoundingClientRect(),
      z = cy.zoom();
    cy.pan({
      x: cy.width() / 2 - ((((e.clientX - r.left) * mini.width) / r.width - ox) / scale) * z,
      y:
        cy.height() / 2 -
        ((((e.clientY - r.top) * mini.height) / r.height - oy) / sy) * vertical(cy, z),
    });
  }
  mini.addEventListener(
    'pointerdown',
    (e) => {
      mini.setPointerCapture(e.pointerId);
      jump(e);
    },
    { signal },
  );
  mini.addEventListener(
    'pointermove',
    (e) => {
      if (mini.hasPointerCapture(e.pointerId)) jump(e);
    },
    { signal },
  );
  function zoom(position: Point, factor: number) {
    zoomAt(cy, position, factor);
  }
  canvas.addEventListener(
    'wheel',
    (e) => {
      e.preventDefault();
      zoom(
        local(e),
        Math.exp(-Math.max(-200, Math.min(200, e.deltaY * (e.deltaMode ? 16 : 1))) * 0.002),
      );
    },
    { passive: false, signal },
  );
  const pointers = new Map<number, Point>();
  let tap: Point | undefined;
  canvas.addEventListener(
    'pointerdown',
    (e) => {
      canvas.setPointerCapture(e.pointerId);
      pointers.set(e.pointerId, local(e));
      tap = pointers.size === 1 ? local(e) : undefined;
    },
    { signal },
  );
  canvas.addEventListener(
    'pointermove',
    (e) => {
      const a = pointers.get(e.pointerId);
      if (!a) return;
      const b = local(e);
      pointers.set(e.pointerId, b);
      if (tap && Math.hypot(tap.x - b.x, tap.y - b.y) < 4) return;
      tap = undefined;
      const other = [...pointers.values()].find((p) => p !== b);
      if (other)
        zoom(
          { x: (a.x + other.x) / 2, y: (a.y + other.y) / 2 },
          Math.hypot(b.x - other.x, b.y - other.y) /
            Math.max(1, Math.hypot(a.x - other.x, a.y - other.y)),
        );
      cy.panBy({ x: (b.x - a.x) / pointers.size, y: (b.y - a.y) / pointers.size });
    },
    { signal },
  );
  canvas.addEventListener(
    'lostpointercapture',
    (e) => {
      pointers.delete(e.pointerId);
      tap = undefined;
    },
    { signal },
  );
  canvas.addEventListener(
    'pointerup',
    (e) => {
      pointers.delete(e.pointerId);
      if (!tap) return;
      const z = cy.zoom(),
        x = (tap.x - cy.pan().x) / z,
        y = (tap.y - cy.pan().y) / vertical(cy, z);
      tap = undefined;
      const node = graph.nodes.find((n) => Math.abs(n.x - x) <= 92 && Math.abs(n.y - y) <= 42);
      if (node) {
        cy.getElementById(node.id).emit('tap');
        return;
      }
      let distance = 6 / z,
        nearest: TreeEdge | undefined;
      for (const edge of graph.edges) {
        const path = edge.path!;
        for (let i = 1; i < path.length; i++) {
          const a = path[i - 1],
            b = path[i];
          const d = Math.hypot(
            Math.max(0, Math.min(a.x, b.x) - x, x - Math.max(a.x, b.x)),
            (Math.max(0, Math.min(a.y, b.y) - y, y - Math.max(a.y, b.y)) * vertical(cy, z)) / z,
          );
          if (d < distance) {
            nearest = edge;
            distance = d;
          }
        }
      }
      if (nearest) cy.getElementById(nearest.id).emit('tap');
    },
    { signal },
  );
  cy.on('viewport resize', queue);
  return {
    update(
      next: TreeGraph,
      id: string | null,
      closed?: Folds,
      info?: TreeNode,
      relation?: string | null,
    ) {
      if (graph !== next || selected !== id) active = highlight(next, id ?? '');
      if (graph !== next) {
        graph = next;
        refreshMap();
      }
      selected = id ?? '';
      folds = closed;
      detail = info;
      edgeId = relation ?? '';
      queue();
    },
    destroy() {
      events.abort();
      cy.off('viewport resize', queue);
      cancelAnimationFrame(frame);
      canvas.remove();
    },
  };
}
