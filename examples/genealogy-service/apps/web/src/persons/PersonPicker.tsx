import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { api } from '../api/client';
import type { MentionCard, Document } from '../api/types';
import { ErrorBox } from '../components/common';
import { factValues, personName } from './catalogue';
import { useRequest } from './useRequest';

export function usePersonDocuments(rows: MentionCard[]) {
  const ids = [...new Set(rows.map((row) => row.document_id))].sort();
  const key = JSON.stringify(ids);
  return useRequest(key, async (signal) => {
    const results = await Promise.allSettled(ids.map((id) => api.document(id, signal)));
    const documents: Record<string, Document> = {};
    let failed = false;
    results.forEach((result, index) => {
      if (result.status === 'fulfilled') documents[ids[index]] = result.value;
      else failed = true;
    });
    return { documents, failed };
  });
}
export function personSourceLabel(row: MentionCard, document?: Document) {
  const page = document?.pages?.find((page) => page.id === row.page_id);
  return [
    document?.title || 'Документ — название не загружено',
    page && `стр. ${page.page_number}`,
    page?.archive_sheet && `лист ${page.archive_sheet}`,
  ]
    .filter(Boolean)
    .join(' · ');
}
export function PersonPicker({
  id,
  title,
  value,
  onChange,
  generation = 0,
  required = false,
  currentOnly = false,
}: {
  id: string;
  title: string;
  value: MentionCard | null;
  onChange: (value: MentionCard | null) => void;
  generation?: number;
  required?: boolean;
  currentOnly?: boolean;
}) {
  const [text, setText] = useState('');
  const [q, setQ] = useState('');
  const [offset, setOffset] = useState(0);
  useEffect(() => {
    const timer = setTimeout(() => setQ(text.trim()), 250);
    return () => clearTimeout(timer);
  }, [text]);
  const key = JSON.stringify([q, offset, generation]);
  const { data, error, loading, retry } = useRequest(key, (signal) =>
    api.mentions(q, offset, signal),
  );
  const rows = data?.items || [];
  const choices =
    value && !rows.some((row) => row.mention_id === value.mention_id) ? [value, ...rows] : rows;
  const sources = usePersonDocuments(choices);
  const documents = sources.data?.documents || {};
  const waiting = loading || text.trim() !== q;
  return (
    <fieldset className="person-picker">
      <legend>
        {title}
        {required && ' *'}
      </legend>
      <label htmlFor={id + '-search'}>
        Поиск по имени или фамилии
        <input
          id={id + '-search'}
          type="search"
          value={text}
          maxLength={200}
          placeholder="Например, Иван Петров"
          onChange={(event) => {
            setText(event.target.value);
            setOffset(0);
          }}
          aria-describedby={id + '-help'}
        />
      </label>
      <p className="muted" id={id + '-help'}>
        Выберите конкретную запись из документа. Одинаковые имена могут относиться к разным людям.
      </p>
      {waiting && <p role="status">Ищем доступные записи…</p>}
      {error && <ErrorBox message={error} retry={retry} />}
      <label htmlFor={id + '-choice'}>Запись о человеке{required && ' *'}</label>
      <select
        id={id + '-choice'}
        name={id}
        aria-label={title}
        required={required}
        value={value?.mention_id || ''}
        aria-describedby={id + '-help'}
        disabled={waiting || !!error}
        onChange={(event) =>
          onChange(choices.find((row) => row.mention_id === event.target.value) || null)
        }
      >
        <option value="">Выберите человека из списка</option>
        {choices.map((row) => (
          <option
            key={row.mention_id}
            value={row.mention_id}
            disabled={currentOnly && !row.current}
          >
            {personName(row)} ·{' '}
            {factValues(row, ['birth_date', 'birth_place', 'residence']) ||
              'биографические сведения не указаны'}{' '}
            · {personSourceLabel(row, documents[row.document_id])} · запись{' '}
            {row === value && !rows.includes(row)
              ? 'выбрана'
              : offset + rows.findIndex((item) => item.mention_id === row.mention_id) + 1}
            {!row.current ? ' · сведения устарели' : ''}
          </option>
        ))}
      </select>
      {!waiting && data && !data.items.length && (
        <p role="status">
          {q
            ? 'По этому имени ничего не найдено. Попробуйте часть имени или другое написание.'
            : 'Доступных записей о людях пока нет. Они появляются после извлечения сведений из документов и добавления в поиск.'}
        </p>
      )}
      {sources.data?.failed && (
        <p className="warning">
          Часть названий документов не загрузилась.{' '}
          <button type="button" className="text-button" onClick={sources.retry}>
            Повторить загрузку названий
          </button>
        </p>
      )}
      {value && (
        <div className="person-selection">
          <strong>Выбрано: {personName(value)}</strong>
          <p className="muted">
            {value.person_id
              ? 'Упоминание установленной личности'
              : 'Отдельное упоминание в документе'}
            {!value.current && ' · сведения устарели'}
          </p>
          <p>{personSourceLabel(value, documents[value.document_id])}</p>
          {value.record.record.mention.original_text && (
            <blockquote className="preserve">
              {value.record.record.mention.original_text}
            </blockquote>
          )}
          <div className="relation-actions">
            <Link
              to={
                '/documents/' +
                encodeURIComponent(value.document_id) +
                '?' +
                new URLSearchParams({ page_id: value.page_id })
              }
            >
              Проверить документ
            </Link>
            <button type="button" className="text-button" onClick={() => onChange(null)}>
              Убрать выбор
            </button>
          </div>
        </div>
      )}
      {data && data.total > 20 && (
        <nav className="picker-pages" aria-label={'Страницы выбора: ' + title}>
          <button
            type="button"
            disabled={waiting || !offset}
            onClick={() => setOffset(Math.max(0, offset - 20))}
          >
            Предыдущие записи
          </button>
          <span>
            {data.items.length
              ? `${offset + 1}–${offset + data.items.length} из ${data.total}`
              : 'На странице нет записей'}
          </span>
          <button
            type="button"
            disabled={waiting || !data.items.length || offset + 20 >= data.total || offset >= 10000}
            onClick={() => setOffset(offset + 20)}
          >
            Следующие записи
          </button>
        </nav>
      )}
    </fieldset>
  );
}
