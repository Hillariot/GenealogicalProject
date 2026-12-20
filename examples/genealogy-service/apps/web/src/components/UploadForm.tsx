import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { api, ApiError, errorText, isAbort } from '../api/client';
import type { GedcomPreview, TabularPreview } from '../api/types';
import { GedcomPreviewPanel } from './GedcomPreview';
import { TabularImportPanel } from './TabularImport';
import { useAuth } from '../auth/AuthProvider';
import { ErrorBox } from './common';
import { kinds } from './common';

const configuredLimit = Number(import.meta.env.VITE_MAX_UPLOAD_BYTES);
export const MAX_UPLOAD_BYTES =
  Number.isFinite(configuredLimit) && configuredLimit > 0 ? configuredLimit : 33554432;
const isGedcom = (name: string) => /\.(ged|gedcom)$/i.test(name);
const isTabular = (name: string) => /\.(csv|sqlite3?|db)$/i.test(name);
const isImport = (name: string) => isGedcom(name) || isTabular(name);
type Preview =
  | { kind: 'gedcom'; value: GedcomPreview; data: FormData }
  | { kind: 'tabular'; value: TabularPreview; data: FormData };

export function validateFile(file: File | undefined, isNew = true) {
  if (!file) return 'Выберите файл.';
  if (!file.size) return 'Файл пустой';
  const limit =
    /\.(docx|txt)$/i.test(file.name) || isImport(file.name)
      ? Math.min(MAX_UPLOAD_BYTES, 8 * 1048576)
      : MAX_UPLOAD_BYTES;
  if (file.size > limit) return 'Файл превышает лимит ' + Math.round(limit / 1048576) + ' МиБ.';
  if (
    !/\.(pdf|jpe?g|png|tiff?|webp|bmp|docx|txt)$/i.test(file.name) &&
    !(isNew && isImport(file.name))
  )
    return 'Неподдерживаемый формат файла';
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
  const [preview, setPreview] = useState<Preview | null>(null);
  const structured = !documentId && isImport(fileName);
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
    if (locked.current || uncertain || preview) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    const input = form.elements.namedItem('file') as HTMLInputElement;
    const file = input.files?.[0];
    const validation = validateFile(file, !documentId);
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
    let saved = false;
    try {
      if (isGedcom(file.name)) {
        const value = await api.previewGedcom(file, controller.current.signal);
        if (!controller.current.signal.aborted) setPreview({ kind: 'gedcom', value, data });
      } else if (isTabular(file.name)) {
        const value = await api.previewTabular(file, controller.current.signal);
        if (!controller.current.signal.aborted) setPreview({ kind: 'tabular', value, data });
      } else {
        const result = await api.upload(data, documentId, controller.current.signal);
        if (!controller.current.signal.aborted) {
          saved = true;
          onSuccess(documentId || result.id);
        }
      }
    } catch (error) {
      if (!isAbort(error)) {
        setError(errorText(error));
        if (
          !isImport(file.name) &&
          error instanceof ApiError &&
          (error.status === 0 || error.status === 408 || error.status >= 500)
        )
          setUncertain(true);
      }
    } finally {
      locked.current = saved;
      setBusy(false);
    }
  }

  async function confirm() {
    if (preview?.kind !== 'gedcom' || locked.current) return;
    locked.current = true;
    setBusy(true);
    setError('');
    controller.current = new AbortController();
    preview.data.set('preview_sha256', preview.value.sha256);
    try {
      const result = await api.confirmGedcom(preview.data, controller.current.signal);
      if (!controller.current.signal.aborted) onSuccess(result.id);
    } catch (error) {
      if (!isAbort(error)) setError(errorText(error));
    } finally {
      locked.current = false;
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
      <fieldset disabled={busy || uncertain || !!preview}>
        <legend>{documentId ? 'Следующая страница' : 'Файл и описание'}</legend>
        <p className="muted">
          Обязательные поля отмечены *. Архивные реквизиты можно не заполнять.
        </p>
        <div className="file-picker">
          <label className="file-trigger">
            <span className="sr-only">Скан документа, PDF или текстовый файл *</span>
            <input
              className="file-input"
              name="file"
              type="file"
              accept={
                '.pdf,.png,.jpg,.jpeg,.tif,.tiff,.webp,.bmp,.docx,.txt' +
                (documentId ? '' : ',.ged,.gedcom,.csv,.sqlite,.sqlite3,.db')
              }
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
            PDF, JPEG, PNG, TIFF, WebP, BMP · до {Math.round(MAX_UPLOAD_BYTES / 1048576)} МиБ. DOCX,
            TXT
            {!documentId && ', GEDCOM, CSV, SQLite'} · до {Math.min(8, MAX_UPLOAD_BYTES / 1048576)}{' '}
            МиБ.
          </small>
        </div>
        <p className="muted">
          Страницы PDF добавляются автоматически в исходном порядке. По умолчанию — до 50 страниц;
          сервер также проверяет разрешение страниц. Изображение или текстовый файл — одна страница
          {!documentId && '. Для GEDCOM, CSV и SQLite доступен предварительный просмотр'}.
        </p>
        {!documentId && (
          <div className="form-grid">
            <label className="wide">
              <span>
                Название документа<span aria-hidden="true"> *</span>
              </span>
              <input
                name="title"
                aria-label="Название документа"
                required
                maxLength={1000}
                placeholder="Например, метрическая книга села Ивановского за 1897 год"
              />
            </label>
            {structured ? (
              <input type="hidden" name="kind" value="other" />
            ) : (
              <label className="wide">
                Тип документа
                <select name="kind" defaultValue="metric_book">
                  {(['newspaper', 'metric_book', 'revision_list', 'other'] as const).map((kind) => (
                    <option key={kind} value={kind}>
                      {kinds[kind]}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <label className="wide">
              Доступ к документу
              <select aria-label="Доступ к документу" name="visibility" defaultValue="shared">
                <option value="shared">Общий — для всех пользователей</option>
                <option value="private">Приватный — только для меня</option>
              </select>
              <small>
                Страницы и результаты наследуют доступ. Видимость выбирается при создании.
              </small>
            </label>
            <label className="wide">
              Описание
              <textarea name="description" rows={3} maxLength={4000} />
            </label>
          </div>
        )}
      </fieldset>
      <details className="upload-additional">
        <summary>Дополнительно — архивные реквизиты и нумерация</summary>
        <p className="muted">
          Для личных фотографий и других неархивных материалов оставьте реквизиты пустыми.
        </p>
        <fieldset disabled={busy || uncertain || !!preview}>
          <legend>
            {documentId ? 'Реквизиты страницы' : 'Архивные реквизиты (необязательно)'}
          </legend>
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
      </details>
      {preview?.kind === 'gedcom' && <GedcomPreviewPanel preview={preview.value} />}
      {preview?.kind === 'tabular' && (
        <TabularImportPanel
          preview={preview.value}
          data={preview.data}
          onSuccess={onSuccess}
          onBack={() => {
            setPreview(null);
            setError('');
          }}
        />
      )}
      {error && <ErrorBox message={error} />}
      {busy && (
        <p role="status">
          {structured
            ? 'Читаем файл…'
            : 'Загружаем и подготавливаем документ… Для PDF это может занять до минуты.'}
        </p>
      )}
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
      {preview?.kind !== 'tabular' && (
        <div className="form-footer">
          <span className="muted">
            Оригинал сохраняется без изменения. Страницы PDF доступны как изображения.
          </span>
          {preview ? (
            <>
              <button
                type="button"
                disabled={busy}
                onClick={() => {
                  setPreview(null);
                  setError('');
                }}
              >
                Вернуться к файлу
              </button>
              <button
                type="button"
                className="primary"
                disabled={busy}
                onClick={() => void confirm()}
              >
                {busy ? 'Импортируем…' : 'Подтвердить импорт'}
              </button>
            </>
          ) : (
            <button className="primary" type="submit" disabled={busy || uncertain}>
              {busy
                ? structured
                  ? 'Читаем файл…'
                  : 'Сохраняем…'
                : structured
                  ? 'Предварительный просмотр'
                  : documentId
                    ? 'Добавить страницу'
                    : 'Загрузить документ'}
            </button>
          )}
        </div>
      )}
    </form>
  );
}
