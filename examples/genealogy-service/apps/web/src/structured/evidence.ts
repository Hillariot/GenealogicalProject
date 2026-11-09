import type { ReviewValue } from '../api/types';
export type Ref = { source_id: string; document_id: string; page_id: string | null; quote: string };
export type Evidence = {
  id: string;
  name?: ReviewValue;
  value?: ReviewValue;
  subject_id?: string;
  predicate?: string;
  source_refs: Ref[];
  original_text?: string;
};
export const predicates: Record<string, string> = {
  sex: 'Пол',
  birth_date: 'Дата рождения',
  birth_place: 'Место рождения',
  death_date: 'Дата смерти',
  death_place: 'Место смерти',
  residence: 'Место жительства',
  age: 'Возраст',
  occupation: 'Занятие',
};
export const unknownValue: ReviewValue = {
  value: null,
  precision: 'unknown',
  earliest: null,
  latest: null,
  original: null,
};
export function object(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}
export function uncertain(value: unknown): ReviewValue {
  const data = object(value);
  return {
    value: typeof data.value === 'string' ? data.value : null,
    precision: ['exact', 'approximate', 'range', 'unknown'].includes(String(data.precision))
      ? (data.precision as ReviewValue['precision'])
      : 'unknown',
    earliest: typeof data.earliest === 'string' ? data.earliest : null,
    latest: typeof data.latest === 'string' ? data.latest : null,
    original: typeof data.original === 'string' ? data.original : null,
  };
}
export function evidence(values: Record<string, unknown>[]): Evidence[] {
  return values
    .filter((item) => typeof item.id === 'string')
    .map((item) => ({
      id: String(item.id),
      name: item.name ? uncertain(item.name) : undefined,
      value: item.value ? uncertain(item.value) : undefined,
      predicate: typeof item.predicate === 'string' ? item.predicate : undefined,
      subject_id: typeof item.subject_id === 'string' ? item.subject_id : undefined,
      original_text: typeof item.original_text === 'string' ? item.original_text : undefined,
      source_refs: Array.isArray(item.source_refs)
        ? item.source_refs
            .map(object)
            .filter(
              (ref) => typeof ref.source_id === 'string' && typeof ref.document_id === 'string',
            )
            .map((ref) => ({
              source_id: String(ref.source_id),
              document_id: String(ref.document_id),
              page_id: typeof ref.page_id === 'string' ? ref.page_id : null,
              quote: typeof ref.quote === 'string' ? ref.quote : '',
            }))
        : [],
    }));
}
export function valueText(value?: ReviewValue | null) {
  if (!value) return '';
  return (
    value.value ??
    (value.precision === 'range' ? [value.earliest, value.latest].filter(Boolean).join(' — ') : '')
  );
}
export const precisionLabels = {
  exact: 'Точное значение',
  approximate: 'Приблизительно',
  range: 'Диапазон',
  unknown: 'Неизвестно',
};
