import { useEffect, useRef } from 'react';
import type { Summary } from '../api/types';

export function DeleteDocumentDialog({
  document,
  onCancel,
  onConfirm,
}: {
  document: Summary;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    dialog.current?.showModal();
  }, []);
  return (
    <dialog
      ref={dialog}
      className="draft-dialog"
      aria-labelledby="delete-document-title"
      onCancel={onCancel}
    >
      <h2 id="delete-document-title">Удалить документ?</h2>
      <p>{document.title}</p>
      <p>Вы действительно хотите удалить этот документ? Это действие нельзя отменить.</p>
      <div className="dialog-actions">
        <button type="button" onClick={onCancel}>
          Отмена
        </button>
        <button type="button" className="danger-button" onClick={onConfirm}>
          Удалить документ
        </button>
      </div>
    </dialog>
  );
}
