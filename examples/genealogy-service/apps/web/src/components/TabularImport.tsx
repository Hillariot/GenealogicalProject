import { useEffect, useRef, useState } from 'react';
import { api, errorText, isAbort } from '../api/client';
import type { TabularPreview, TabularReview, TablePreview } from '../api/types';
import { ErrorBox } from './common';

const personFields = [
  ['name', 'Полное имя'],
  ['id', 'Идентификатор человека'],
  ['sex', 'Пол'],
  ['birth_date', 'Дата рождения'],
  ['birth_place', 'Место рождения'],
  ['death_date', 'Дата смерти'],
  ['death_place', 'Место смерти'],
  ['residence', 'Место жительства'],
  ['father_id', 'Идентификатор отца'],
  ['mother_id', 'Идентификатор матери'],
  ['spouse_id', 'Идентификатор супруга'],
] as const;

const relationFields = [
  ['subject', 'Идентификатор первого человека'],
  ['target', 'Идентификатор второго человека'],
  ['kind', 'Тип связи'],
] as const;

type Columns = Record<string, string>;

function TableSample({ table }: { table: TablePreview }) {
  if (!table.rows.length) return <p className="muted">В таблице нет записей.</p>;
  return (
    <div className="import-table-scroll">
      <table>
        <caption>Первые записи таблицы {table.name}</caption>
        <thead>
          <tr>
            {table.columns.map((column) => (
              <th scope="col" key={column}>
                {column}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {table.rows.map((row, index) => (
            <tr key={index}>
              {row.map((cell, column) => (
                <td key={column}>{cell || '—'}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function ColumnFields({
  fields,
  table,
  values,
  required,
  onChange,
}: {
  fields: readonly (readonly [string, string])[];
  table: TablePreview;
  values: Columns;
  required: string[];
  onChange: (values: Columns) => void;
}) {
  return (
    <div className="form-grid">
      {fields.map(([field, label]) => (
        <label key={field}>
          {label}
          <select
            value={values[field] || ''}
            onChange={(event) => {
              const next = { ...values };
              if (event.target.value) next[field] = event.target.value;
              else delete next[field];
              onChange(next);
            }}
          >
            <option value="">{required.includes(field) ? 'Выберите столбец' : 'Пропустить'}</option>
            {table.columns.map((column) => (
              <option key={column}>{column}</option>
            ))}
          </select>
        </label>
      ))}
    </div>
  );
}

export function TabularImportPanel({
  preview,
  data,
  onBack,
  onSuccess,
}: {
  preview: TabularPreview;
  data: FormData;
  onBack: () => void;
  onSuccess: (id: string) => void;
}) {
  const [personTable, setPersonTable] = useState(preview.tables[0].name);
  const [relationTable, setRelationTable] = useState('');
  const [people, setPeople] = useState<Columns>({});
  const [relations, setRelations] = useState<Columns>({});
  const [review, setReview] = useState<TabularReview | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const locked = useRef(false);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);

  const personSample = preview.tables.find((table) => table.name === personTable)!;
  const relationSample = preview.tables.find((table) => table.name === relationTable);
  const needsIds = !!(relationSample || people.father_id || people.mother_id || people.spouse_id);
  const ready =
    people.name &&
    (!needsIds || people.id) &&
    (!relationSample || relationFields.every(([field]) => relations[field]));

  function invalidateReview() {
    setReview(null);
    setError('');
  }

  async function submit(confirm: boolean) {
    if (!ready || locked.current || (confirm && !review)) return;
    locked.current = true;
    setBusy(true);
    setError('');
    controller.current = new AbortController();
    const signal = controller.current.signal;
    const body = new FormData();
    if (confirm) for (const [key, value] of data) body.set(key, value);
    else body.set('file', data.get('file')!);
    body.set(
      'mapping',
      JSON.stringify({
        people_table: personTable,
        people,
        ...(relationSample && { relationships_table: relationTable, relationships: relations }),
      }),
    );
    try {
      if (confirm && review) {
        body.set('review_sha256', review.sha256);
        const document = await api.confirmTabular(body, signal);
        if (!signal.aborted) onSuccess(document.id);
      } else {
        const result = await api.reviewTabular(body, signal);
        if (!signal.aborted) setReview(result);
      }
    } catch (exception) {
      if (!isAbort(exception)) setError(errorText(exception));
    } finally {
      locked.current = false;
      setBusy(false);
    }
  }

  return (
    <section className="panel" aria-label="Сопоставление импортируемых данных">
      <h2>Сопоставление полей {preview.format === 'csv' ? 'CSV' : 'SQLite'}</h2>
      {preview.delimiter && (
        <p className="muted">
          Разделитель: {preview.delimiter === '\t' ? 'табуляция' : preview.delimiter}
        </p>
      )}
      <fieldset disabled={busy}>
        <legend>Люди</legend>
        {preview.format === 'sqlite' && (
          <label>
            Таблица людей
            <select
              value={personTable}
              onChange={(event) => {
                setPersonTable(event.target.value);
                setPeople({});
                invalidateReview();
              }}
            >
              {preview.tables.map((table) => (
                <option key={table.name}>{table.name}</option>
              ))}
            </select>
          </label>
        )}
        <TableSample table={personSample} />
        <ColumnFields
          fields={personFields}
          table={personSample}
          values={people}
          required={needsIds ? ['name', 'id'] : ['name']}
          onChange={(values) => {
            setPeople(values);
            invalidateReview();
          }}
        />
      </fieldset>
      {preview.format === 'sqlite' && (
        <fieldset disabled={busy}>
          <legend>Отдельная таблица связей</legend>
          <label>
            Таблица связей
            <select
              value={relationTable}
              onChange={(event) => {
                setRelationTable(event.target.value);
                setRelations({});
                invalidateReview();
              }}
            >
              <option value="">Пропустить</option>
              {preview.tables.map((table) => (
                <option key={table.name}>{table.name}</option>
              ))}
            </select>
          </label>
          {relationSample && (
            <>
              <TableSample table={relationSample} />
              <p className="muted">
                Типы связей: parent, adoptive_parent, spouse, sibling. Для родительства первый
                человек — родитель, второй — ребёнок.
              </p>
              <ColumnFields
                fields={relationFields}
                table={relationSample}
                values={relations}
                required={relationFields.map(([field]) => field)}
                onChange={(values) => {
                  setRelations(values);
                  invalidateReview();
                }}
              />
            </>
          )}
        </fieldset>
      )}
      {needsIds && !people.id && (
        <p className="warning">Для импорта связей нужен столбец с идентификатором человека.</p>
      )}
      {review && (
        <section aria-label="Проверенный импорт">
          <h3>Результат проверки</h3>
          <p>
            Людей: {review.person_count}. Связей: {review.relationship_count}.
          </p>
          <p>Сведения будут добавлены как отдельные упоминания.</p>
          {review.warnings.map((warning) => (
            <p key={warning} className="warning">
              {warning}
            </p>
          ))}
          <ul>
            {review.people.map((person) => (
              <li key={person.source_id}>
                {person.name}
                {Object.entries(person.facts).map(([key, value]) => (
                  <div key={key}>
                    {personFields.find(([field]) => field === key)?.[1] || key}: {value}
                  </div>
                ))}
              </li>
            ))}
          </ul>
          {review.relationships.length > 0 && (
            <ul>
              {review.relationships.map((edge) => (
                <li key={JSON.stringify(edge)}>
                  {review.people.find((person) => person.source_id === edge.subject)?.name ||
                    'Имя неизвестно'}{' '}
                  · {edge.kind} ·{' '}
                  {review.people.find((person) => person.source_id === edge.target)?.name ||
                    'Имя неизвестно'}
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
      {error && <ErrorBox message={error} />}
      <div className="form-footer">
        <button type="button" disabled={busy} onClick={onBack}>
          Вернуться к файлу
        </button>
        {review ? (
          <button
            type="button"
            className="primary"
            disabled={busy}
            onClick={() => void submit(true)}
          >
            {busy ? 'Импортируем…' : 'Подтвердить импорт'}
          </button>
        ) : (
          <button
            type="button"
            className="primary"
            disabled={busy || !ready}
            onClick={() => void submit(false)}
          >
            {busy ? 'Проверяем…' : 'Проверить сопоставление'}
          </button>
        )}
      </div>
    </section>
  );
}
