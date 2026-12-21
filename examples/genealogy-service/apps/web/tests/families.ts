import { relation } from './tree-fixtures';
export const sizes = [10, 50, 100, 250, 500, 1000, 2000];
export const shapes = [
  'mixed',
  'chain',
  'wide',
  'siblings',
  'deep',
  'disjoint',
  'cycle',
  'pedigree',
  'incomplete',
  'multiple',
  'crossed',
];
export function name(i: number) {
  return i % 23 === 9
    ? 'Александра Константиновна Преображенская-Соловьёва'
    : i % 11 === 5
      ? 'Иван Лесков'
      : ['Анна', 'Пётр', 'Мария', 'Иван', 'Софья', 'Михаил'][i % 6] +
        ' ' +
        ['Волков', 'Серов', 'Орлов', 'Лесков'][Math.floor(i / 6) % 4] +
        ' · ' +
        i;
}
export function family(n: number, shape = 'mixed', seed = 321) {
  const random = () => (seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 4294967296;
  const rows: ReturnType<typeof relation>[] = [];
  function add(a: number, b: number, marriage = false) {
    const id = 'r' + String(rows.length).padStart(6, '0');
    rows.push(
      relation(id, 'm' + a, 'm' + b, {
        status: rows.length % 7 ? 'confirmed' : 'proposed',
        confidence_percent: 83,
        ...(marriage ? ({ type: 'spouse', direction: 'symmetric' } as const) : {}),
        result: { subject: { label: name(a) }, object: { label: name(b) } },
      }),
    );
  }
  if (shape === 'mixed' || shape === 'multiple') {
    // Three spouses in each cluster, two separate child groups with the same central parent.
    for (let i = 0; i < n; i += 3) {
      if (i + 1 < n) add(i, i + 1, true);
      if (i + 2 < n) add(i, i + 2, true);
      if (i) {
        const p = 3 * Math.floor((i / 3 - 1) / 4);
        add(p, i);
        add(p + 1 + ((i / 3 - 1) % 2), i);
        if (shape === 'mixed' && i > 15 && i + 1 < n && i % 15 === 0) add(p - 3, i + 1);
      }
    }
  } else {
    for (let i = 1; i < n; i++) {
      if (shape === 'disjoint' && i % 7 === 0 && i !== n - 1) continue;
      const parent =
        shape === 'wide' || shape === 'siblings'
          ? 0
          : shape === 'chain' || shape === 'cycle'
            ? i - 1
            : shape === 'deep'
              ? Math.max(0, i - 2)
              : Math.floor((i - 1) / 2);
      if (shape !== 'siblings' || i > 1) add(shape === 'disjoint' ? i - 1 : parent, i);
      else add(0, 1, true);
      if (shape === 'siblings' && i > 1) add(1, i);
      if (shape === 'pedigree' && i > 4) add(parent - 1, i);
      if (shape === 'crossed' && i > 5) add(Math.floor(random() * parent), i);
    }
    if (shape === 'cycle') add(n - 1, 0);
  }
  for (let i = rows.length - 1; i > 0; i--) {
    const j = Math.floor(random() * (i + 1));
    [rows[i], rows[j]] = [rows[j], rows[i]];
  }
  return rows;
}
