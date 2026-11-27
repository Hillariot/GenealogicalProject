import type { GedcomPreview } from '../api/types';

const events: Record<string, string> = {
  birth: 'Рождение',
  death: 'Смерть',
  baptism: 'Крещение',
  burial: 'Погребение',
  residence: 'Место жительства',
};
const relations = {
  spouse: 'Супруги',
  parent: 'Родитель и ребёнок',
  adoptive_parent: 'Приёмный родитель и ребёнок',
};

export function GedcomPreviewPanel({ preview }: { preview: GedcomPreview }) {
  const names = new Map(preview.people.map((person) => [person.source_id, person.name]));
  return (
    <section className="panel" aria-label="Предварительный просмотр GEDCOM">
      <h2>Предварительный просмотр GEDCOM {preview.version}</h2>
      <p>
        Людей: {preview.people.length}. Связей: {preview.relationships.length}.
      </p>
      <p>
        Подтверждение добавит записи из файла как новые упоминания. Существующие люди останутся
        отдельными записями.
      </p>
      {preview.warnings.length > 0 && (
        <ul className="warning">
          {preview.warnings.map((warning, index) => (
            <li key={index}>{warning}</li>
          ))}
        </ul>
      )}
      <details open>
        <summary>Люди</summary>
        <ul>
          {preview.people.map((person) => (
            <li key={person.source_id}>
              {person.name || 'Имя неизвестно'} <code>{person.source_id}</code>
              {person.events.map((event, index) => (
                <div key={index}>
                  {[events[event.kind] || event.kind, event.date, event.place]
                    .filter(Boolean)
                    .join(' · ')}
                </div>
              ))}
            </li>
          ))}
        </ul>
      </details>
      <details open>
        <summary>Семейные связи</summary>
        <ul>
          {preview.relationships.map((link, index) => (
            <li key={index}>
              {relations[link.kind]} · {names.get(link.subject) || link.subject} и{' '}
              {names.get(link.target) || link.target} <code>{link.family_id}</code>
              {link.date && ' · ' + link.date}
              {link.place && ' · ' + link.place}
            </li>
          ))}
        </ul>
      </details>
    </section>
  );
}
