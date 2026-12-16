import type { CataloguePerson } from '../api/persons';
import type { MentionCard } from '../api/types';
import { object, uncertain, valueText, precisionLabels } from '../structured/evidence';

export const PAGE_SIZE = 20;
export const groups = {
  none: 'Без группировки',
  surname: 'По фамилии',
  period: 'По столетию',
  place: 'По месту',
  confirmed: 'По подтверждённым связям',
} as const;
export function catalogueParams(params: URLSearchParams) {
  const query = new URLSearchParams({ limit: String(PAGE_SIZE) });
  for (const name of ['q', 'surname', 'place', 'document_id']) {
    const value = params.get(name)?.trim().slice(0, 200);
    if (value) query.set(name, value);
  }
  for (const name of ['period_from', 'period_to']) {
    const value = params.get(name);
    if (value && /^[0-9]{1,4}$/.test(value) && Number(value) > 0)
      query.set(name, String(Number(value)));
  }
  const confirmed = params.get('confirmed');
  if (confirmed === 'true' || confirmed === 'false') query.set('confirmed', confirmed);
  const group = params.get('group_by') || 'surname';
  query.set('group_by', Object.hasOwn(groups, group) ? group : 'none');
  const raw = Number(params.get('offset'));
  const offset =
    Number.isSafeInteger(raw) && raw >= 0 && raw <= 10000000
      ? Math.floor(raw / PAGE_SIZE) * PAGE_SIZE
      : 0;
  query.set('offset', String(offset));
  return query;
}
export function personName(row: MentionCard) {
  const value = uncertain(row.record.record.mention.name);
  return valueText(value) || 'Имя не указано';
}
export function factValues(row: MentionCard, predicates: string[]) {
  return row.record.record.facts
    .filter((fact) => predicates.includes(String(fact.predicate)))
    .map((fact) => {
      const value = uncertain(fact.value);
      const text = valueText(value);
      if (!text) return '';
      const precision =
        value.precision === 'approximate' || value.precision === 'range'
          ? precisionLabels[value.precision] + ': '
          : '';
      const calendar =
        fact.calendar === 'julian'
          ? ' (юлианский календарь)'
          : fact.calendar === 'gregorian'
            ? ' (григорианский календарь)'
            : '';
      return precision + text + calendar;
    })
    .filter(Boolean)
    .join('; ');
}
export function basicInfo(row: MentionCard) {
  return (
    factValues(row, ['occupation', 'estate', 'social_status']) || 'Основные сведения не указаны'
  );
}
export const personPath = (row: MentionCard) => '/persons/' + encodeURIComponent(row.mention_id);
export const treePath = (row: MentionCard) =>
  '/tree?' + new URLSearchParams({ participant_id: row.mention_id });
export function explanationText(value: unknown) {
  const explanation = object(value);
  return String(
    explanation.description || explanation.message || explanation.code || 'Основание не описано',
  );
}

export function catalogueGroups(rows: CataloguePerson[], by: string) {
  const result = new Map<string, { key: string; label: string; items: CataloguePerson[] }>();
  for (const row of rows) {
    const value = row.catalogue?.group;
    const key = value == null || value === '' ? 'unknown' : 'value:' + value;
    let group = result.get(key);
    if (!group) {
      const label =
        value == null || value === ''
          ? 'Сведения для группировки не указаны'
          : by === 'period' && /^\d+$/.test(value)
            ? `${value}–${Number(value) + 99}`
            : value;
      group = { key, label, items: [] };
      result.set(key, group);
    }
    group.items.push(row);
  }
  return [...result.values()];
}
