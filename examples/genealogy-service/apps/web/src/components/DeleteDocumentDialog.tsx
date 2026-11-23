import { useEffect, useRef, useState } from 'react';
import { api, errorText, isAbort } from '../api/client';
import type { Summary, DocumentDeletion } from '../api/types';
import { ErrorBox } from './common';

export function DeleteDocumentDialog({
  document,
  onCancel,
  onDeleted,
}: {
  document: Summary;
  onCancel: () => void;
  onDeleted: (result: DocumentDeletion) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const lock = useRef(false);
  const controller = useRef<AbortController | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    dialog.current?.showModal();
    return () => controller.current?.abort();
  }, []);
  async function remove() {
    if (lock.current) return;
    lock.current = true;
    setBusy(true);
    setError('');
    controller.current = new AbortController();
    try {
      const result = await api.deleteDocument(document.id, controller.current.signal);
      if (!controller.current.signal.aborted) onDeleted(result);
    } catch (error) {
      if (!isAbort(error)) setError('Не удалось удалить документ. ' + errorText(error));
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  return (
    <dialog
      ref={dialog}
      className="draft-dialog"
      aria-labelledby="delete-document-title"
      onCancel={(event) => {
        if (lock.current) event.preventDefault();
        else onCancel();
      }}
    >
      <h2 id="delete-document-title">Удалить документ?</h2>
      <p>{document.title}</p>
      <p>Вы действительно хотите удалить этот документ? Это действие нельзя отменить.</p>
      {error && <ErrorBox message={error} />}
      <div className="dialog-actions">
        <button type="button" onClick={onCancel} disabled={busy}>
          Отмена
        </button>
        <button
          type="button"
          className="danger-button"
          onClick={() => void remove()}
          disabled={busy}
        >
          {busy ? 'Удаляем…' : 'Удалить документ'}
        </button>
      </div>
    </dialog>
  );
}
