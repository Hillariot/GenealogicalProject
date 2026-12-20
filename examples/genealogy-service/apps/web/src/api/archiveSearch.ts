import type { components } from './schema';

type Schemas = components['schemas'];
export type ArchiveSearchRequest = Schemas['ArchiveSearchRequest'];
export type ArchiveSearchResponse = Schemas['ArchiveSearchResponse'];
export type ArchiveSearchHit = Schemas['ArchiveSearchHit'];
export type WordSearchRequest = Schemas['WordSearchRequest'];
export type WordSearchResponse = Schemas['FullTextResult'];
export type WordSearchHit = Schemas['FullTextHit'];
export const relevanceLevel = (score: number) =>
  score >= 80 ? 'Высокое' : score >= 50 ? 'Среднее' : 'Низкое';
export type SearchEvidence = ArchiveSearchHit['evidence'];

export const emptyFilters = {
  text: '',
  surname: '',
  given_name: '',
  patronymic: '',
  spellings: '',
  mode: 'normal',
  date: '',
  date_to: '',
  precision: 'exact',
  semantic: 'birth',
  calendar: 'unknown',
  date_required: 'preferred',
  place: '',
  place_semantic: 'birth',
  place_required: 'preferred',
  relative: '',
  role: 'parent',
  relative_required: 'preferred',
  kind: '',
  source: '',
  document: '',
  repository: '',
  fond: '',
  inventory: '',
  file: '',
  sort: 'score_desc',
  limit: '20',
  stale: 'false',
};
export type SearchFilters = typeof emptyFilters;
const limits: Partial<Record<keyof SearchFilters, number>> = {
  text: 10000,
  surname: 64,
  given_name: 64,
  patronymic: 64,
  spellings: 2056,
  relative: 200,
  source: 200,
  document: 200,
};
export function restoreFilters(params: URLSearchParams): SearchFilters {
  const filters = { ...emptyFilters };
  for (const key of Object.keys(filters) as (keyof SearchFilters)[]) {
    filters[key] = (params.get(key) ?? filters[key]).slice(0, limits[key] ?? 512);
  }
  return filters;
}
export function filterParams(filters: SearchFilters) {
  const params = new URLSearchParams();
  for (const key of Object.keys(emptyFilters) as (keyof SearchFilters)[]) {
    if (filters[key] && filters[key] !== emptyFilters[key]) params.set(key, filters[key]);
  }
  return params;
}
export function searchRequest(filters: SearchFilters): ArchiveSearchRequest {
  const f = Object.fromEntries(
    Object.entries(filters).map(([k, v]) => [k, v.trim()]),
  ) as SearchFilters;
  const body: ArchiveSearchRequest = {
    schema_version: 'c-03.5',
    sort: 'score_desc',
    limit: Number(f.limit),
    include_stale: f.stale === 'true',
    include_proposed_relationships: false,
    conflict_policy: 'allow_alternatives',
    dates: [],
    places: [],
    relatives: [],
    sources: [],
  };
  if (
    !['exact', 'normal', 'fuzzy', 'prefix'].includes(f.mode) ||
    !['10', '20', '50'].includes(f.limit)
  )
    throw new Error('Проверьте режим и размер страницы.');
  const spellings = f.spellings
    .split(/\r?\n/)
    .map((v) => v.trim())
    .filter(Boolean);
  if (f.mode === 'prefix') {
    if (!f.text || f.text.trim().split(/\s+/).at(-1)!.length < 3)
      throw new Error(
        'Для поиска по началу слова введите текст; последнее слово должно содержать хотя бы три буквы.',
      );
    if (
      [
        f.surname,
        f.given_name,
        f.patronymic,
        f.spellings,
        f.date,
        f.date_to,
        f.place,
        f.relative,
        f.repository,
        f.fond,
        f.inventory,
        f.file,
      ].some(Boolean)
    )
      throw new Error(
        'Поиск по началу слова использует поле «Текст документа». Очистите остальные критерии; можно оставить вид документа, документ и источник.',
      );
  }
  if (spellings.length > 8 || spellings.some((v) => v.length < 2 || v.length > 256))
    throw new Error('Допустимо до 8 вариантов написания, от 2 до 256 символов каждый.');
  const componentCount = [f.surname, f.given_name, f.patronymic].filter(Boolean).length;
  if (componentCount && spellings.some((value) => value.split(/\s+/).length !== componentCount))
    throw new Error(
      'В каждом варианте написания повторите все заполненные части ФИО в порядке: фамилия, имя, отчество.',
    );
  if (f.surname || f.given_name || f.patronymic || spellings.length) {
    body.name = {
      matching_mode: f.mode as 'normal' | 'exact' | 'fuzzy',
      alternative_spellings: spellings,
      requirement: 'required',
    };
    for (const key of ['surname', 'given_name', 'patronymic'] as const)
      if (f[key]) {
        if (f[key].length < 2) throw new Error('Часть имени должна содержать хотя бы два символа.');
        body.name[key] = f[key];
      }
  }
  if (f.text)
    body.text = {
      text: f.text,
      matching_mode: f.mode === 'exact' ? 'exact' : 'normal',
      requirement: 'required',
    };
  if (f.date || f.date_to) {
    if (
      !['exact', 'approximate', 'range'].includes(f.precision) ||
      !['birth', 'death', 'event', 'document'].includes(f.semantic) ||
      !['unknown', 'julian', 'gregorian'].includes(f.calendar)
    )
      throw new Error('Проверьте тип и календарь даты.');
    if (!f.date || (f.precision === 'range' && !f.date_to))
      throw new Error('Укажите начало и конец периода.');
    if (f.precision !== 'range' && f.date_to) throw new Error('Для двух дат выберите период.');
    const date =
      f.precision === 'range'
        ? { precision: 'range' as const, earliest: f.date, latest: f.date_to }
        : { precision: f.precision as 'exact' | 'approximate', value: f.date };
    body.dates = [
      {
        semantic: f.semantic as 'birth' | 'death' | 'event' | 'document',
        date: { ...date, calendar: f.calendar as 'unknown' | 'julian' | 'gregorian' },
        requirement: f.date_required === 'required' ? 'required' : 'preferred',
      },
    ];
  }
  if (f.place)
    body.places = [
      {
        semantic: f.place_semantic as 'birth' | 'death' | 'event' | 'document' | 'residence',
        value: f.place,
        requirement: f.place_required === 'required' ? 'required' : 'preferred',
      },
    ];
  if (f.relative)
    body.relatives = [
      {
        role: f.role as
          'parent' | 'child' | 'spouse' | 'sibling' | 'adoptive_parent' | 'adoptive_child',
        mention_id: f.relative,
        parentage: 'unknown',
        requirement: f.relative_required === 'required' ? 'required' : 'preferred',
      },
    ];
  body.sources = [];
  if (f.kind) body.sources.push({ field: 'document_type', value: f.kind, requirement: 'required' });
  if (f.source) body.sources.push({ field: 'source_id', value: f.source, requirement: 'required' });
  if (f.document)
    body.sources.push({ field: 'document_id', value: f.document, requirement: 'required' });
  for (const key of ['repository', 'fond', 'inventory', 'file'] as const)
    if (f[key])
      body.sources.push({
        field: 'archive',
        archive_key: key,
        value: f[key],
        requirement: 'required',
      });
  if (
    !body.name &&
    !body.text &&
    !body.dates?.length &&
    !body.places?.length &&
    !body.relatives?.length &&
    !body.sources.length
  )
    throw new Error('Укажите хотя бы один критерий поиска.');
  return body;
}
export function sourcePath(
  e: Pick<SearchEvidence, 'document_id' | 'page_id' | 'input_version_id'>,
) {
  return (
    '/documents/' +
    encodeURIComponent(e.document_id) +
    '/source?' +
    new URLSearchParams({ page: e.page_id, version: e.input_version_id })
  );
}
// Offsets from Python are Unicode code points, not JavaScript UTF-16 units.
export function verifiedSpan(text: string, e: Pick<SearchEvidence, 'start' | 'end' | 'quote'>) {
  const chars = Array.from(text);
  return Number.isSafeInteger(e.start) &&
    Number.isSafeInteger(e.end) &&
    e.start! >= 0 &&
    e.end! > e.start! &&
    e.end! <= chars.length &&
    chars.slice(e.start!, e.end!).join('') === e.quote
    ? {
        before: chars.slice(0, e.start!).join(''),
        quote: e.quote,
        after: chars.slice(e.end!).join(''),
      }
    : null;
}

export function archiveLink(raw: string | null | undefined) {
  if (!raw) return null;
  try {
    const url = new URL(raw);
    return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password
      ? url.href
      : null;
  } catch {
    return null;
  }
}
