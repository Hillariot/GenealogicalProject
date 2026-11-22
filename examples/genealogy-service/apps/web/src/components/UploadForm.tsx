import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { api, ApiError, errorText, isAbort } from '../api/client';
import { useAuth } from '../auth/AuthProvider';
import { ErrorBox } from './common';
import { kinds } from './common';

const configuredLimit = Number(import.meta.env.VITE_MAX_UPLOAD_BYTES);
export const MAX_UPLOAD_BYTES =
  Number.isFinite(configuredLimit) && configuredLimit > 0 ? configuredLimit : 33554432;
export function validateFile(file: File | undefined) {
  if (!file || !file.size) return 'Выберите непустое изображение.';
  if (file.size > MAX_UPLOAD_BYTES)
    return 'Файл превышает лимит ' + Math.round(MAX_UPLOAD_BYTES / 1048576) + ' МиБ.';
  if (
    !['image/jpeg', 'image/png', 'image/tiff', 'image/x-tiff'].includes(file.type) &&
    !/\.(jpe?g|png|tiff?)$/i.test(file.name)
  )
    return 'Поддерживаются JPEG, PNG и одностраничный TIFF.';
  return '';
}
export function UploadForm({
  documentId,
  nextPage = 1,
  onSuccess,
}: {
  documentId?: string;
  nextPage?: number;
  onSuccess: (id: string) => void;
}) {
  const { user } = useAuth();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [uncertain, setUncertain] = useState(false);
  const [fileName, setFileName] = useState('');
  const locked = useRef(false);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);
  if (user?.role !== 'researcher')
    return (
      <p className="permission-note" role="status">
        Загрузка доступна только исследователю. Для вашей роли открыт просмотр документов.
      </p>
    );

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (locked.current || uncertain) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    const input = form.elements.namedItem('file') as HTMLInputElement;
    const file = input.files?.[0];
    const validation = validateFile(file);
    if (validation || !file) {
      setError(validation);
      return;
    }
    data.set('file', file);
    if (!documentId && !String(data.get('title') || '').trim()) {
      setError('Укажите название документа.');
      return;
    }
    for (const [key, value] of [...data.entries()]) {
      if (typeof value === 'string') {
        if (!value.trim()) data.delete(key);
        else data.set(key, value.trim());
      }
    }
    locked.current = true;
    setBusy(true);
    setError('');
    controller.current = new AbortController();
    try {
      const result = await api.upload(data, documentId, controller.current.signal);
      if (!controller.current.signal.aborted) onSuccess(documentId || result.id);
    } catch (error) {
      if (!isAbort(error)) {
        setError(errorText(error));
        if (
          error instanceof ApiError &&
          (error.status === 0 || error.status === 408 || error.status >= 500)
        )
          setUncertain(true);
      }
      locked.current = false;
    } finally {
      setBusy(false);
    }
  }
  const field = (name: string, label: string, maxLength = 4000) => (
    <label key={name}>
      {label}
      <input name={name} maxLength={maxLength} disabled={busy || uncertain} />
    </label>
  );
  return (
    <form
      onSubmit={submit}
      className="upload-form"
      aria-label={documentId ? 'Добавить страницу' : 'Загрузить документ'}
    >
      <fieldset disabled={busy || uncertain}>
        <legend>{documentId ? 'Следующая страница' : '01 / Изображение и описание'}</legend>
        <div className="file-picker">
          <label className="file-trigger">
            <span className="sr-only">Скан документа</span>
            <input
              className="file-input"
              name="file"
              type="file"
              accept=".jpg,.jpeg,.png,.tif,.tiff,image/jpeg,image/png,image/tiff"
              required
              onChange={(event) => setFileName(event.target.files?.[0]?.name || '')}
            />
            <span className="file-button" aria-hidden="true">
              Выбрать файл
            </span>
          </label>
          <span className="selectable-text" role="status">
            {fileName || 'Файл не выбран'}
          </span>
          <small>
            JPEG, PNG, одностраничный TIFF · до {Math.round(MAX_UPLOAD_BYTES / 1048576)} МиБ
          </small>
        </div>
        <p className="muted">
          Каждый скан загружается отдельной страницей. Окончательную проверку формата, размера и
          числа кадров выполняет сервер.
        </p>
        {!documentId && (
          <div className="form-grid">
            <label className="wide">
              Название документа
              <input
                name="title"
                required
                maxLength={1000}
                placeholder="Например, метрическая книга села Ивановского за 1897 год"
              />
            </label>
            <label className="wide">
              Тип документа
              <select name="kind" defaultValue="metric_book">
                {(['newspaper', 'metric_book', 'revision_list'] as const).map((kind) => (
                  <option key={kind} value={kind}>
                    {kinds[kind]}
                  </option>
                ))}
              </select>
            </label>
            <label className="wide">
              Описание
              <textarea name="description" rows={3} maxLength={4000} />
            </label>
          </div>
        )}
      </fieldset>
      <fieldset disabled={busy || uncertain}>
        <legend>{documentId ? 'Реквизиты страницы' : '02 / Архивные реквизиты'}</legend>
        <div className="form-grid">
          {!documentId && (
            <>
              {field('repository', 'Архив')}
              {field('fond', 'Фонд')}
              {field('inventory', 'Опись')}
              {field('archive_file', 'Дело')}
            </>
          )}
          {field('archive_sheet', 'Лист')}
          {field('scan_number', 'Номер скана')}
          <label>
            Номер страницы
            <input
              name="page_number"
              type="number"
              required
              min={1}
              max={2147483647}
              step={1}
              defaultValue={nextPage}
            />
          </label>
          {!documentId && (
            <label className="wide">
              Примечание к источнику
              <textarea name="source_description" rows={2} maxLength={4000} />
            </label>
          )}
        </div>
      </fieldset>
      {error && <ErrorBox message={error} />}
      {uncertain && (
        <div className="warning">
          <p>
            Сервер мог сохранить файл. Проверьте{' '}
            <Link to={documentId ? '/documents/' + documentId : '/documents'}>
              документы и страницы
            </Link>{' '}
            перед новой попыткой.
          </p>
          <label className="check">
            <input
              type="checkbox"
              onChange={() => {
                setUncertain(false);
                setError('');
              }}
            />
            Я проверил(а): файл не был сохранён
          </label>
        </div>
      )}
      <div className="form-footer">
        <span className="muted">Оригинал сохраняется без изменения.</span>
        <button className="primary" type="submit" disabled={busy || uncertain}>
          {busy ? 'Сохраняем…' : documentId ? 'Добавить страницу' : 'Загрузить документ'}
        </button>
      </div>
    </form>
  );
}
