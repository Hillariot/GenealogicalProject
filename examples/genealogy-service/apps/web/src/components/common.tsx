import type { Archive, Kind } from '../api/types';
export const kinds: Record<Kind, string> = {
  newspaper: 'Газетная публикация',
  metric_book: 'Метрическая книга',
  revision_list: 'Ревизская сказка',
  other: 'Другой документ',
};
export const date = (value: string) =>
  new Intl.DateTimeFormat('ru-RU', { day: '2-digit', month: 'long', year: 'numeric' }).format(
    new Date(value),
  );
export function ArchiveLine({ archive }: { archive: Archive | null }) {
  if (!archive) return <span className="muted">Архивные реквизиты не указаны</span>;
  const parts = [
    archive.repository,
    archive.fond && 'Ф. ' + archive.fond,
    archive.inventory && 'Оп. ' + archive.inventory,
    archive.file && 'Д. ' + archive.file,
    archive.sheets && 'Л. ' + archive.sheets,
  ].filter(Boolean);
  return <span>{parts.join(' · ') || 'Архивные реквизиты не указаны'}</span>;
}
export function ErrorBox({ message, retry }: { message: string; retry?: () => void }) {
  return (
    <div className="error-box" role="alert">
      <span>{message}</span>
      {retry && (
        <button className="text-button" onClick={retry}>
          Повторить запрос
        </button>
      )}
    </div>
  );
}
