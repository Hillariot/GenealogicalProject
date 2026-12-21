import type { Relation } from '../api/types';
import { object } from '../structured/evidence';
export const relationTypes = {
  parent: 'Родитель → ребёнок',
  adoptive_parent: 'Приёмный родитель → ребёнок',
  spouse: 'Супруги',
  sibling: 'Братья / сёстры',
};
export const relationStatuses = {
  proposed: 'Предположение — требует проверки',
  confirmed: 'Подтверждено исследователем',
  rejected: 'Отклонено — не действующее родство',
};
export function participantLabel(row: Pick<Relation, 'result'>, end: 'source' | 'target') {
  const value = object(row.result[end === 'source' ? 'subject' : 'object']).label;
  return typeof value === 'string' && value.trim() ? value : 'Имя не указано';
}
export function hasContradictions(row: Pick<Relation, 'result' | 'evidence'>) {
  return (
    row.evidence.some((item) => item.contradictory === true) || row.result.contradictory === true
  );
}
export function participantTitles(kind: Relation['type']) {
  return kind === 'parent'
    ? ['Родитель', 'Ребёнок']
    : kind === 'adoptive_parent'
      ? ['Приёмный родитель', 'Приёмный ребёнок']
      : kind === 'spouse'
        ? ['Первый супруг', 'Второй супруг']
        : ['Первый человек', 'Второй человек'];
}
