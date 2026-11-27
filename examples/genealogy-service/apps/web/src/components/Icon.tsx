export type IconName =
  | 'documents'
  | 'search'
  | 'persons'
  | 'relationships'
  | 'tree'
  | 'upload'
  | 'menu'
  | 'close'
  | 'reset-filters'
  | 'logout';

export function Icon({ name }: { name: IconName }) {
  return (
    <svg className="ui-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <use href={import.meta.env.BASE_URL + 'icons.svg#' + name} />
    </svg>
  );
}
