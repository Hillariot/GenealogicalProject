/** Redact internal references only in expandable details, never in the API payload. */
export function displayDetails(value: unknown) {
  return JSON.stringify(
    value,
    (key, item) => {
      if (/(^|_)(ids?|sha256)$/i.test(key) || /^id_[a-f0-9]{16,}$/i.test(key)) return undefined;
      if (typeof item === 'string' && /^id_[a-f0-9]{16,}$/i.test(item)) return '—';
      return item;
    },
    2,
  );
}
