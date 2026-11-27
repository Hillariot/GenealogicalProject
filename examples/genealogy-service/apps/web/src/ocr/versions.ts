import type { Artifact, Page } from '../api/types';
export const isStructuredImport = (mime?: string) =>
  mime === 'application/x-gedcom' || mime === 'text/csv' || mime === 'application/vnd.sqlite3';

export type TextVersion = {
  artifact: Artifact;
  text: string | null;
  status: string;
  quality: string;
};
function object(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}
// ResultService.public_payload exposes data.text; never normalize OCR characters.
export function textVersion(artifact: Artifact): TextVersion | null {
  if (!['recognition', 'correction', 'source_text'].includes(artifact.kind)) return null;
  const data = object(artifact.payload.data);
  return {
    artifact,
    text: typeof data.text === 'string' ? data.text : null,
    status:
      artifact.kind === 'correction'
        ? 'manual'
        : artifact.kind === 'source_text'
          ? 'completed'
          : typeof data.status === 'string'
            ? data.status
            : 'unknown',
    quality: typeof data.quality_status === 'string' ? data.quality_status : '',
  };
}
export function pageVersions(versions: Artifact[], pageId: string) {
  return versions
    .filter((version) => version.page_id === pageId)
    .map(textVersion)
    .filter((value): value is TextVersion => value !== null);
}
export function currentTextVersion(versions: Artifact[], pageId: string) {
  const available = pageVersions(versions, pageId);
  return (
    available.find((value) => value.artifact.kind === 'correction' && value.text !== null) ??
    available.find((value) => value.status !== 'failed' && value.text !== null)
  );
}
export function versionKind(version: Artifact) {
  if (version.kind === 'source_text') return 'Текст исходного файла';
  return version.kind === 'correction' ? 'Ручное исправление' : 'Автоматический OCR';
}
export function versionLabel(version: Artifact) {
  const timestamp = new Intl.DateTimeFormat('ru-RU', {
    dateStyle: 'short',
    timeStyle: 'medium',
  }).format(new Date(version.created_at));
  return versionKind(version) + ' · ' + timestamp + ' · ' + version.id;
}
export function reprocessInputs(
  pages: Page[],
  versions: Artifact[],
  selected: Record<string, string>,
) {
  const inputs: string[] = [];
  for (const page of pages) {
    const version = versions.find(
      (item) => item.id === selected[page.id] && item.page_id === page.id,
    );
    if (!version || textVersion(version)?.text == null) return null;
    inputs.push(version.id);
  }
  return inputs.length ? inputs : null;
}
