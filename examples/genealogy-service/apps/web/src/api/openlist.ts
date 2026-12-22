import type { components } from './schema';

type Schemas = components['schemas'];
export type OpenListSearch = Schemas['BackendSearchResult'];
export type OpenListCard = Schemas['OpenListExtraction'];
export type OpenListCandidate = Schemas['ExternalPersonCandidate'];
export type OpenListDecision = Schemas['OpenListReviewRead'];
export type OpenListDecisions = Schemas['OpenListReviewList'];
export type OpenListDecisionRequest = Schemas['OpenListReviewRequest'];
export type OpenListImportPreview = Schemas['OpenListImportPreview'];
export type OpenListImportConfirm = Schemas['OpenListImportConfirm'];
export type OpenListImportRead = Schemas['OpenListImportRead'];
export type OpenListRecordKey = { page_id: number; revision_id: number; snapshot_id?: string };
export type OpenListRecordLookup = (
  { page_id: number; title?: never } | { title: string; page_id?: never }
) & { revision_id?: number; snapshot_id?: string };

function lookupId(value: string): number {
  const identifier = Number(value);
  if (!/^[1-9][0-9]*$/.test(value) || !Number.isSafeInteger(identifier)) {
    throw new Error('Укажите положительный целочисленный ID.');
  }
  return identifier;
}

function lookupTitle(value: string): string {
  const title = value.replaceAll('_', ' ').trim();
  if (
    !title ||
    title.length > 255 ||
    /\.php$/i.test(title) ||
    /[:|#?\\/\u0000-\u001f\u007f]/u.test(title)
  ) {
    throw new Error('Укажите название основной страницы «Открытого списка».');
  }
  return title;
}

export function parseOpenListLookup(value: string, revision = ''): OpenListRecordLookup {
  const input = value.trim();
  let revisionId = revision.trim() ? lookupId(revision.trim()) : undefined;
  let key: OpenListRecordLookup;
  if (input.startsWith('https://')) {
    if (
      !/^https:\/\/ru\.openlist\.wiki(?::443)?(?:[/?]|$)/i.test(input) ||
      /[\\\u0000-\u001f\u007f]/u.test(input)
    )
      throw new Error('Некорректный адрес «Открытого списка».');
    try {
      decodeURIComponent(input); // Reject malformed percent encoding before URL normalization.
    } catch {
      throw new Error('В ссылке повреждена кодировка. Скопируйте её заново с официального сайта.');
    }
    const url = new URL(input);
    if (
      url.protocol !== 'https:' ||
      url.hostname !== 'ru.openlist.wiki' ||
      url.username ||
      url.password ||
      url.port ||
      url.hash
    ) {
      throw new Error('Допустим HTTPS-адрес страницы ru.openlist.wiki.');
    }
    const params = url.searchParams;
    for (const name of params.keys()) {
      if (!['title', 'curid', 'oldid'].includes(name) || params.getAll(name).length !== 1) {
        throw new Error('Неоднозначные параметры URL.');
      }
    }
    if (params.has('oldid')) {
      const oldid = lookupId(params.get('oldid')!);
      if (revisionId !== undefined && revisionId !== oldid) {
        throw new Error('Указаны разные редакции.');
      }
      revisionId = oldid;
    }
    const path = decodeURIComponent(url.pathname).replace(/^\/index\.php(?=\/|$)/, '');
    const pathTitle = path.replace(/^\//, '');
    const selectorCount =
      Number(Boolean(pathTitle)) + Number(params.has('title')) + Number(params.has('curid'));
    if (selectorCount !== 1) throw new Error('Укажите одну страницу.');
    key = params.has('curid')
      ? { page_id: lookupId(params.get('curid')!) }
      : { title: lookupTitle(params.get('title') ?? pathTitle) };
  } else {
    key = /^[0-9]+$/.test(input) ? { page_id: lookupId(input) } : { title: lookupTitle(input) };
  }
  return revisionId === undefined ? key : { ...key, revision_id: revisionId };
}
export type OpenListQuery = {
  criteria: Pick<Schemas['SearchQuery'], 'text' | 'place' | 'limit'>;
  characteristics?: Pick<Schemas['PersonCharacteristic'], 'text'>[];
};
