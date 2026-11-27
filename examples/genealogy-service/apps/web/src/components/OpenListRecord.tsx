import type { MentionCard } from '../api/types';
import type { OpenListCandidate, OpenListCard } from '../api/openlist';
import { personName, personPath } from '../persons/catalogue';
import { object, predicates, precisionLabels, uncertain, valueText } from '../structured/evidence';
import { Link } from 'react-router-dom';

const labels = {
  ...predicates,
  surname: 'Фамилия',
  given_name: 'Имя',
  patronymic: 'Отчество',
  full_name: 'ФИО',
  alternative_name: 'Вариант имени',
  arrest_date: 'Дата ареста',
  conviction_date: 'Дата осуждения',
  execution_date: 'Дата расстрела',
  rehabilitation_date: 'Дата реабилитации',
  residence_place: 'Место жительства',
  nationality: 'Национальность',
  social_status: 'Социальное положение',
  party_membership: 'Партийность',
  sentence: 'Приговор',
  charge: 'Обвинение',
  archive_reference: 'Архивная ссылка',
  source_reference: 'Источник сведений',
} as Record<string, string>;
const vital = ['birth_date', 'death_date', 'birth_place', 'death_place'];

export function OpenListSourceLink({ url, children }: { url: string; children: string }) {
  const link = URL.canParse(url) ? new URL(url) : null;
  return link?.origin === 'https://ru.openlist.wiki' && !link.username && !link.password ? (
    <a href={link.href} target="_blank" rel="noreferrer">
      {children}
    </a>
  ) : (
    <span>{children}</span>
  );
}

export function historicalFactLabel(predicate: string) {
  return labels[predicate] || predicate;
}

export function historicalValueText(value: unknown) {
  const field = uncertain(value);
  const text = valueText(field) || field.original || 'Не указано';
  const calendar = object(value).calendar;
  const qualifier = field.precision === 'exact' ? '' : ' · ' + precisionLabels[field.precision];
  return (
    text +
    qualifier +
    (calendar === 'julian'
      ? ' · юлианский календарь'
      : calendar === 'gregorian'
        ? ' · григорианский календарь'
        : '')
  );
}
function Facts({ facts, brief = false }: { facts: Record<string, unknown>[]; brief?: boolean }) {
  const keys = new Set(vital);
  for (const fact of facts) {
    const predicate = String(fact.predicate);
    if (
      !brief ||
      [
        'residence',
        'occupation',
        'nationality',
        'social_status',
        'arrest_date',
        'sentence',
        'execution_date',
      ].includes(predicate)
    )
      keys.add(predicate);
  }
  return (
    <dl>
      {[...keys].map((predicate) => {
        const entries = facts.filter((fact) => fact.predicate === predicate);
        return (
          <div key={predicate}>
            <dt>{historicalFactLabel(predicate)}</dt>
            {entries.length ? (
              entries.map((fact, index) => (
                <dd key={String(fact.id || index)}>
                  {historicalValueText(fact.value)}
                  {Array.isArray(fact.contradicts_ids) && fact.contradicts_ids.length > 0 && (
                    <span className="warning"> · Противоречивое сведение</span>
                  )}
                  {!brief && typeof fact.quote === 'string' && (
                    <blockquote>{fact.quote}</blockquote>
                  )}
                </dd>
              ))
            ) : (
              <dd>Не указано</dd>
            )}
          </div>
        );
      })}
    </dl>
  );
}

export function externalName(card: OpenListCard) {
  const parts = card.name_parts;
  const full = card.record.assertions.find((fact) => fact.predicate === 'full_name');
  return (
    (full && valueText(uncertain(full.value))) ||
    [parts?.surname, parts?.given_name, parts?.patronymic].filter(Boolean).join(' ') ||
    card.record.source.title
  );
}

export function ExternalRecord({ card, brief = false }: { card: OpenListCard; brief?: boolean }) {
  return (
    <>
      <h3>{externalName(card)}</h3>
      <p>
        <OpenListSourceLink url={card.record.source.url}>Оригинальная карточка</OpenListSourceLink>
        {' · Редакция '}
        {card.record.revision_id}
      </p>
      <Facts facts={card.record.assertions} brief={brief} />
      {!brief && (
        <>
          {card.classification !== 'person' && (
            <p className="warning">Карточка не распознана как запись об одном человеке.</p>
          )}
          {[...card.issues, ...card.record.limitations].map((issue, index) => (
            <p className="warning" key={index}>
              {issue}
            </p>
          ))}
          {card.record.attribution && <p>{card.record.attribution}</p>}
          <details>
            <summary>Исходный текст редакции</summary>
            <pre className="source-text">{card.record.content}</pre>
          </details>
        </>
      )}
    </>
  );
}

export function LocalRecord({ row }: { row: MentionCard }) {
  return (
    <>
      <h3>
        <Link to={personPath(row)}>{personName(row)}</Link>
      </h3>
      <blockquote className="preserve">{row.record.record.mention.original_text}</blockquote>
      <Facts
        facts={row.record.record.facts.map((fact) => ({
          ...fact,
          value: { ...object(fact.value), calendar: fact.calendar ?? object(fact.value).calendar },
        }))}
      />
      {!row.current && <p className="warning">Индекс упоминания устарел.</p>}
    </>
  );
}

export function OpenListRelevance({ candidate }: { candidate: OpenListCandidate }) {
  const groups = [
    ['Совпавшие признаки', candidate.relevance.positives],
    ['Расхождения', candidate.relevance.negatives],
    ['Неопределённые признаки', candidate.relevance.uncertain],
    ['Недостающие сведения', candidate.relevance.missing],
  ] as const;
  return (
    <div>
      <p>Релевантность запросу: {candidate.relevance.score} из 100</p>
      <details>
        <summary>Основания оценки</summary>
        {groups
          .filter(([, factors]) => factors.length > 0)
          .map(([label, factors]) => (
            <div key={label}>
              <h4>{label}</h4>
              <ul>
                {factors.map((factor, index) => (
                  <li key={index}>{factor.description}</li>
                ))}
              </ul>
            </div>
          ))}
      </details>
    </div>
  );
}
