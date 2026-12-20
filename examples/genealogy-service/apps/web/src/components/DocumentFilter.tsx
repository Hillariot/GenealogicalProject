import { useState } from 'react';
import { api } from '../api/client';
import { useRequest } from '../persons/useRequest';
import { ErrorBox } from './common';

export function DocumentFilter({
  value,
  change,
  active,
}: {
  active: boolean;
  value: string;
  change: (id: string) => void;
}) {
  const [offset, setOffset] = useState(0);
  const [choosing, setChoosing] = useState(false);
  const loadList = active && (!value || choosing);
  const list = useRequest(String(loadList) + offset, (signal) =>
    !loadList ? Promise.resolve(null) : api.documents('', offset, signal, 50),
  );
  const rows = list.data?.items || [];
  const missing = value && !rows.some((row) => row.id === value);
  const selected = useRequest(missing ? value : '', (signal) =>
    missing ? api.document(value, signal) : Promise.resolve(null),
  );
  if (value && !choosing)
    return (
      <div>
        <input type="hidden" name="document_id" value={value} />
        <p>Документ-источник · {selected.data?.title || 'Выбранный документ'}</p>
        <button type="button" onClick={() => setChoosing(true)}>
          Изменить документ
        </button>
        <button type="button" onClick={() => change('')}>
          Все документы
        </button>
      </div>
    );
  return (
    <div>
      <label>
        Документ-источник
        <select name="document_id" value={value} onChange={(event) => change(event.target.value)}>
          <option value="">Все документы</option>
          {missing && <option value={value}>{selected.data?.title || 'Выбранный документ'}</option>}
          {rows.map((row) => (
            <option key={row.id} value={row.id}>
              {row.title} · {new Date(row.created_at).toLocaleDateString('ru-RU')}
            </option>
          ))}
        </select>
      </label>
      {list.error && <ErrorBox message={list.error} retry={list.retry} />}
      {offset > 0 && (
        <button type="button" onClick={() => setOffset(offset - 50)}>
          Предыдущие документы
        </button>
      )}
      {list.data && offset + 50 < list.data.total && (
        <button type="button" onClick={() => setOffset(offset + 50)}>
          Следующие документы
        </button>
      )}
    </div>
  );
}
