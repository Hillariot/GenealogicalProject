import { useEffect, useId, useRef, useState } from 'react';
import { api, ApiError, errorText, isAbort } from '../api/client';
import type { Artifact } from '../api/types';
import { useAuth } from '../auth/AuthProvider';
import { useDraftGuard } from '../navigation/DraftGuard';
import { textVersion, versionKind } from '../ocr/versions';
import { ErrorBox } from './common';

export function OcrEditor({
  version,
  readOnly = false,
  onSaved,
  onRefresh,
}: {
  version: Artifact;
  readOnly?: boolean;
  onSaved: (version: Artifact) => void;
  onRefresh: () => void;
}) {
  const value = textVersion(version)!;
  const original = value.text ?? '';
  const [text, setText] = useState(original);
  const [editing, setEditing] = useState(false);
  const editorId = useId();
  const textInput = useRef<HTMLTextAreaElement>(null);
  const editButton = useRef<HTMLButtonElement>(null);
  const wasEditing = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [conflict, setConflict] = useState(false);
  const { user } = useAuth();
  const { setDirty, discardRevision, dirty: anyDirty } = useDraftGuard();
  const writable = user?.role === 'researcher' && !readOnly;
  const dirty = text !== original;
  const lock = useRef(false);
  const attempt = useRef<{ version: string; text: string; id: string } | null>(null);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => {
    if (editing) textInput.current?.focus();
    else if (wasEditing.current) editButton.current?.focus();
    wasEditing.current = editing;
  }, [editing]);
  useEffect(() => {
    setDirty(dirty);
  }, [dirty, setDirty]);
  const lastDiscard = useRef(discardRevision);
  useEffect(() => {
    if (lastDiscard.current !== discardRevision) {
      lastDiscard.current = discardRevision;
      setText(original);
      setEditing(false);
      setError('');
      setConflict(false);
    }
  }, [discardRevision, original]);
  useEffect(
    () => () => {
      controller.current?.abort();
      setDirty(false);
    },
    [setDirty],
  );
  async function save() {
    if (!writable || !editing || !dirty || lock.current) return;
    lock.current = true;
    setBusy(true);
    setError('');
    setConflict(false);
    const submitted = text;
    if (attempt.current?.version !== version.id || attempt.current?.text !== submitted)
      attempt.current = { version: version.id, text: submitted, id: crypto.randomUUID() };
    controller.current = new AbortController();
    try {
      const saved = await api.correct(
        version.document_id,
        version.id,
        { correction_id: attempt.current.id, based_on_sha256: version.sha256, text: submitted },
        controller.current.signal,
      );
      if (controller.current.signal.aborted) return;
      if (
        saved.document_id !== version.document_id ||
        saved.page_id !== version.page_id ||
        textVersion(saved)?.text !== submitted
      )
        throw new ApiError(
          502,
          'Ответ сохранения не совпал с отправленным текстом. Обновите историю перед повтором.',
        );
      setDirty(false);
      onSaved(saved);
    } catch (error) {
      if (!isAbort(error)) {
        setError(errorText(error));
        setConflict(error instanceof ApiError && error.status === 409);
      }
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  return (
    <div className="ocr-editor">
      {anyDirty && !dirty && (
        <p className="warning">Сначала сохраните или отмените правку структурированных сведений.</p>
      )}
      <div className="version-meta">
        <span className={'badge ' + (version.kind === 'correction' ? 'completed' : 'neutral')}>
          {versionKind(version)}
        </span>
        {version.kind !== 'source_text' && <span>Состояние OCR: {value.status}</span>}
        {value.quality && <span>Качество: {value.quality}</span>}
        <small>
          Версия: <code>{version.id}</code>
        </small>
        <small>
          SHA-256: <code>{version.sha256}</code>
        </small>
        {version.parent_version_id && (
          <small>
            Основана на: <code>{version.parent_version_id}</code>
          </small>
        )}
      </div>
      {value.text === null && (
        <p className="warning">
          В этой версии нет распознанного текста.{' '}
          {writable
            ? 'Можно внести ручную транскрипцию и сохранить её новой версией.'
            : 'Доступен только просмотр сведений о версии.'}
        </p>
      )}
      {value.status === 'partial' && (
        <p className="warning">Распознавание завершено частично. Проверьте текст по оригиналу.</p>
      )}
      {writable && !editing && (
        <div className="editor-actions">
          <button
            ref={editButton}
            type="button"
            className="primary"
            aria-controls={editorId}
            title="Вручную исправить распознанный текст или вписать транскрипцию"
            disabled={busy || anyDirty}
            onClick={() => setEditing(true)}
          >
            Вписать текст
          </button>
        </div>
      )}
      {editing && (
        <p className="notice" role="status">
          Ручное редактирование. Исправьте текст по скану, затем сохраните или отмените изменения.
        </p>
      )}
      <label className="ocr-text-label">
        Текст страницы
        <textarea
          id={editorId}
          ref={textInput}
          aria-label="Текст страницы"
          className="ocr-text"
          value={text}
          readOnly={!editing || !writable || busy || (anyDirty && !dirty)}
          maxLength={2000000}
          spellCheck={false}
          autoCorrect="off"
          autoCapitalize="off"
          onChange={(event) => {
            if (!editing || !writable || busy || (anyDirty && !dirty)) return;
            setText(event.target.value);
            setDirty(event.target.value !== original);
          }}
        />
      </label>
      {!writable && <p className="muted">Режим чтения: исправления доступны исследователю.</p>}
      {error && <ErrorBox message={error} />}
      {conflict && (
        <div className="warning" role="status">
          <strong>Конфликт версии. Ваш текст сохранён в поле.</strong>
          <p>
            Базовая сумма или correction_id не приняты сервером. Автоматического переноса правок на
            другую версию нет.
          </p>
          <button onClick={onRefresh}>Обновить историю, сохранив мой текст</button>
          <p>
            Выберите актуальную версию в истории. Перед отказом от несохранённого текста появится
            предупреждение.
          </p>
        </div>
      )}
      {writable && editing && (
        <div className="editor-footer">
          <span role="status">
            {dirty ? 'Есть несохранённые изменения' : 'Текст версии с сервера'}
          </span>
          <div className="editor-actions">
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                setText(original);
                setDirty(false);
                setEditing(false);
                setError('');
                setConflict(false);
              }}
            >
              Отменить редактирование
            </button>
            <button
              type="button"
              className="primary"
              disabled={!dirty || busy}
              onClick={() => void save()}
            >
              {busy ? 'Сохраняем…' : 'Сохранить новую версию'}
            </button>
          </div>
        </div>
      )}
      <p className="muted editor-note">
        Сохранение создаёт отдельную версию. Исходный OCR и предыдущие исправления остаются в
        истории.
      </p>
    </div>
  );
}
