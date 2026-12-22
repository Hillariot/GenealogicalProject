import type { ArchiveSearchRequest, ArchiveSearchResponse } from './archiveSearch';
import type { WordSearchRequest, WordSearchResponse } from './archiveSearch';
import { openListError } from './openlistMessages';
import type { MatchList, MatchDetail, MatchDecision } from './matches';
import type {
  OpenListCard,
  OpenListDecision,
  OpenListDecisions,
  OpenListDecisionRequest,
  OpenListImportConfirm,
  OpenListImportPreview,
  OpenListImportRead,
  OpenListQuery,
  OpenListRecordLookup,
  OpenListSearch,
} from './openlist';
import type {
  Relation,
  RelationList,
  GraphList,
  RelationHistory,
  RelationDecision,
  ManualRelation,
  MentionCard,
  MentionList,
  Document,
  DocumentList,
  GedcomPreview,
  TabularPreview,
  TabularReview,
  DocumentDeletion,
  Job,
  Kind,
  Page,
  SessionRead,
  User,
  Artifact,
  ResultList,
  CorrectionRequest,
  StructuredResult,
  StructuredCorrectionRequest,
  StructuredCorrectionList,
  StructuredCorrection,
} from './types';

import type {
  PersonCatalogue,
  PersonMatchList,
  PersonSearchRequest,
  PersonSearchResult,
} from './persons';

const messages: Record<number, string> = {
  400: 'Не удалось прочитать запрос.',
  401: 'Сессия завершена. Войдите снова.',
  403: 'Недостаточно прав для этого действия.',
  404: 'Запись не найдена или недоступна.',
  408: 'Время загрузки истекло. Проверьте каталог перед повторной отправкой.',
  409: 'Конфликт данных. Проверьте выбранную версию или номер страницы.',
  413: 'Превышен допустимый размер файла или изображения.',
  415: 'Неподдерживаемый формат файла',
  422: 'Проверьте поля формы и целостность файла.',
  429: 'Слишком много попыток. Попробуйте позже.',
  503: 'Сервис временно недоступен.',
};
export class ApiError extends Error {
  constructor(
    public status: number,
    message = messages[status] || 'Не удалось выполнить запрос.',
  ) {
    super(message);
  }
}
export const errorText = (error: unknown) =>
  error instanceof Error ? error.message : 'Не удалось выполнить запрос.';
export const isAbort = (error: unknown) =>
  (error instanceof Error || error instanceof DOMException) && error.name === 'AbortError';

export class ApiClient {
  private csrfToken: string | null = null;
  private session = new AbortController();
  onExpired: (() => void) | undefined;
  onForbidden: (() => void) | undefined;

  constructor(private fetcher: typeof fetch = (...args) => fetch(...args)) {}
  clearSession() {
    this.csrfToken = null;
    this.session.abort();
    this.session = new AbortController();
  }

  private async request<T>(
    path: string,
    init: RequestInit = {},
    authenticated = true,
    format: 'json' | 'blob' = 'json',
  ): Promise<T> {
    const csrf = authenticated ? this.csrfToken : null;
    if (authenticated && !csrf) throw new ApiError(401);
    const session = this.session;
    const headers = new Headers(init.headers);
    if (csrf && !['GET', 'HEAD', 'OPTIONS'].includes(init.method || 'GET'))
      headers.set('X-CSRF-Token', csrf);
    const signals = [session.signal, ...(init.signal ? [init.signal] : [])];
    const signal = AbortSignal.any(signals);
    let response: Response;
    try {
      response = await this.fetcher('/api/v1' + path, {
        ...init,
        headers,
        signal,
        cache: 'no-store',
        credentials: 'same-origin',
        redirect: 'error',
      });
    } catch (error) {
      if (isAbort(error)) throw error;
      throw new ApiError(0, 'Нет связи с API. Проверьте подключение.');
    }
    if (signal.aborted) throw new DOMException('Session changed', 'AbortError');
    if (!response.ok) {
      if (response.status === 401 && authenticated && csrf !== this.csrfToken && this.csrfToken) {
        // A request started before another tab replaced the cookie must not expire the new session.
        throw new ApiError(409, 'Сессия изменилась. Повторите запрос.');
      }
      if (response.status === 401 && authenticated) {
        this.clearSession();
        this.onExpired?.();
      }
      if (response.status === 403 && authenticated && path !== '/auth/me') this.onForbidden?.();
      let importError: string | undefined;
      if (response.status === 409 && path.startsWith('/openlist/imports/')) {
        const body = await response.json().catch(() => ({}));
        const reviewRequired = [
          'Open List revision changed; review the match again',
          'Latest Open List decision must confirm the match',
          'Local mention changed; review the match again',
          'Local document was removed',
        ];
        importError = reviewRequired.includes(body.error)
          ? 'Исходные сведения или решение изменились. Откройте актуальные карточки и проверьте совпадение снова.'
          : 'Изменения в предпросмотре. Загрузите его снова и проверьте выбор.';
      }
      let uploadError: string | undefined;
      let externalError: string | undefined;
      if (path.startsWith('/openlist/') && [404, 422, 429, 502, 503].includes(response.status)) {
        const body = await response.json().catch(() => ({}));
        externalError = openListError(body && typeof body === 'object' ? body : {});
      }
      if ([409, 413, 415, 422].includes(response.status) && path.startsWith('/documents')) {
        const allowed = [
          'Неподдерживаемый формат файла',
          'Файл повреждён или не является корректным PDF',
          'PDF защищён паролем. Сохраните копию без защиты и загрузите её',
          'PDF превышает лимит страниц или разрешения. Разделите его на несколько файлов',
          'Подготовка PDF заняла слишком много времени. Разделите его на несколько файлов',
          'Недопустимый номер последней страницы',
          'Документ используется общими генеалогическими свидетельствами. Сначала разрешите связанные записи.',
          'Связанные данные изменились или используются другими записями. Обновите список и повторите удаление.',
          'История документа содержит неоднозначные зависимости; удаление отменено.',
          'Файл пустой',
          'В файле нет текста или найдены недопустимые символы',
          'Текст повреждён в указанной кодировке',
          'Не удалось определить кодировку TXT. Сохраните файл в UTF-8',
          'Содержимое файла не соответствует формату TXT',
          'Файл повреждён или не является корректным DOCX',
          'Распакованный DOCX превышает допустимый размер',
          'DOCX содержит повторяющиеся записи или зашифрован',
          'DOCX с макросами или активными вложениями не поддерживается',
          'DOCX содержит неподдерживаемое активное содержимое',
          'DOCX содержит запрещённые объявления XML',
          'Требуется обычный документ DOCX без макросов',
          'В DOCX отсутствует основной документ Word',
          'В DOCX отсутствует основной текст',
          'Файл изменился. Повторите предварительный просмотр GEDCOM',
          'Этот импорт GEDCOM был удалён',
          'Этот импорт был удалён',
          'Импорт хранится отдельным документом',
          'Сведения уже сохранены при подтверждении импорта',
          'Исходный файл фиксируется при импорте',
          'Используйте предварительный просмотр для импорта файла',
          'Ошибка кодировки GEDCOM. Экспортируйте файл в UTF-8',
          'Кодировка GEDCOM не поддерживается. Экспортируйте файл в UTF-8',
          'Файл превышает допустимый размер',
          'Текстовый файл превышает допустимый размер',
          'Текст превышает лимит в 2 000 000 символов',
          'В GEDCOM нет записей о людях',
          'Поддерживаются GEDCOM 5.5, 5.5.1 и 7.0',
          'Для GEDCOM 7 требуется UTF-8',
          'Превышен лимит длины строки или числа строк GEDCOM',
          'Импорт GEDCOM хранится отдельным документом',
          'Сведения GEDCOM уже сохранены при подтверждении импорта',
          'Для текстовой страницы распознавание скана не требуется',
          'Обязательные записи HEAD и TRLR отсутствуют или повреждены',
          'Недопустимый или повторный идентификатор GEDCOM',
          'У записи INDI или FAM отсутствует идентификатор',
          'За один раз можно импортировать до 500 человек и 500 семей',
          'За один раз можно импортировать до 1500 семейных связей',
          'Файл повреждён или не является корректным изображением',
          'Формат содержимого файла не соответствует расширению',
          'Загружайте по одному изображению на страницу документа',
        ];
        const body = await response.json().catch(() => ({}));
        const gedcomErrors = [
          'Недопустимая строка GEDCOM ',
          'Неверный уровень вложенности GEDCOM в строке ',
          'Противоречивый состав семьи ',
          'GEDCOM содержит ссылки на отсутствующие записи: ',
        ];
        if (
          typeof body.error === 'string' &&
          (allowed.includes(body.error) ||
            (path.startsWith('/documents/gedcom/') &&
              gedcomErrors.some((prefix) => body.error.startsWith(prefix))) ||
            (path.startsWith('/documents/tabular/') && body.error.length <= 350))
        )
          uploadError = body.error;
      }
      throw new ApiError(
        response.status,
        path === '/auth/login' && response.status === 401
          ? 'Неверный логин или пароль.'
          : response.status === 422 && path.startsWith('/relationships')
            ? 'Проверьте участников, поля и даты. Для большого списка или анализа сузьте фильтры и область документа.'
            : (importError ?? externalError ?? uploadError),
      );
    }
    if (response.status === 204) return undefined as T;
    const result = (format === 'blob' ? await response.blob() : await response.json()) as T;
    if (signal.aborted) throw new DOMException('Request cancelled', 'AbortError');
    return result;
  }

  async login(login: string, password: string) {
    const result = await this.request<SessionRead>(
      '/auth/login',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Session-Mode': 'cookie' },
        body: JSON.stringify({ login, password }),
      },
      false,
    );
    this.clearSession();
    this.csrfToken = result.csrf_token;
    try {
      const user = await this.me();
      return { user, expiresAt: result.expires_at };
    } catch (error) {
      this.clearSession();
      throw error;
    }
  }
  async restore(signal?: AbortSignal) {
    try {
      const result = await this.request<SessionRead>('/auth/session', { signal }, false);
      this.csrfToken = result.csrf_token;
      return { user: result.user, expiresAt: result.expires_at };
    } catch (error) {
      if (error instanceof ApiError && error.status === 401 && this.csrfToken) {
        this.clearSession();
        this.onExpired?.();
      }
      throw error;
    }
  }
  me(signal?: AbortSignal) {
    return this.request<User>('/auth/me', { signal });
  }
  async logout() {
    const csrf = this.csrfToken;
    if (!csrf) return;
    let response: Response;
    try {
      response = await this.fetcher('/api/v1/auth/logout', {
        method: 'POST',
        headers: { 'X-CSRF-Token': csrf },
        credentials: 'same-origin',
        cache: 'no-store',
        redirect: 'error',
        signal: AbortSignal.timeout(15000),
      });
    } catch {
      throw new ApiError(0, 'Нет связи с API.');
    }
    if (!response.ok && response.status !== 401) throw new ApiError(response.status);
    this.clearSession();
  }
  deleteDocument(id: string, signal?: AbortSignal) {
    return this.request<DocumentDeletion>('/documents/' + encodeURIComponent(id), {
      method: 'DELETE',
      signal: AbortSignal.any([AbortSignal.timeout(30000), ...(signal ? [signal] : [])]),
    });
  }
  graphRelationships(params: URLSearchParams, signal?: AbortSignal) {
    return this.request<GraphList>('/relationships/graph/snapshot?' + params, { signal });
  }
  relationships(params: URLSearchParams, signal?: AbortSignal) {
    return this.request<RelationList>('/relationships?' + params, { signal });
  }
  relationship(id: string, signal?: AbortSignal) {
    return this.request<Relation>('/relationships/' + encodeURIComponent(id), { signal });
  }
  relationHistory(id: string, offset = 0, signal?: AbortSignal) {
    return this.request<RelationHistory>(
      '/relationships/' + encodeURIComponent(id) + '/history?limit=20&offset=' + offset,
      { signal },
    );
  }
  decideRelation(id: string, body: RelationDecision, signal?: AbortSignal) {
    return this.request('/relationships/' + encodeURIComponent(id) + '/decision', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal,
    });
  }
  manualRelation(body: ManualRelation, signal?: AbortSignal) {
    return this.request<Relation>('/relationships/manual', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal,
    });
  }
  inferRelations(documentId: string, signal?: AbortSignal) {
    return this.request('/relationships/infer', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ document_id: documentId }),
      signal,
    });
  }
  openListSearch(body: OpenListQuery, signal?: AbortSignal) {
    return this.request<OpenListSearch>('/openlist/search/advanced', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal,
    });
  }
  previewOpenListImport(reviewId: string, signal?: AbortSignal) {
    return this.request<OpenListImportPreview>('/openlist/imports/preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ review_id: reviewId }),
      signal,
    });
  }
  confirmOpenListImport(body: OpenListImportConfirm) {
    return this.request<OpenListImportRead>('/openlist/imports/confirm', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
  }
  openListCard(key: OpenListRecordLookup, signal?: AbortSignal) {
    return this.request<OpenListCard>('/openlist/records', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(key),
      signal,
    });
  }
  openListDecisions(mention: string, offset: number, page?: number, signal?: AbortSignal) {
    const query = new URLSearchParams({ mention_id: mention, offset: String(offset) });
    if (page !== undefined) query.set('page_id', String(page));
    return this.request<OpenListDecisions>('/openlist/decisions?' + query, { signal });
  }
  decideOpenList(body: OpenListDecisionRequest) {
    return this.request<OpenListDecision>('/openlist/decisions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
  }
  mention(id: string, signal?: AbortSignal) {
    return this.request<MentionCard>('/mentions/' + encodeURIComponent(id), { signal });
  }
  mentions(q = '', offset = 0, signal?: AbortSignal) {
    return this.request<MentionList>(
      '/mentions?' + new URLSearchParams({ q, offset: String(offset), limit: '20' }),
      { signal },
    );
  }
  personCatalogue(params: URLSearchParams, signal?: AbortSignal) {
    return this.request<PersonCatalogue>('/mentions?' + params, { signal });
  }
  personMatches(id: string, offset = 0, signal?: AbortSignal) {
    return this.request<PersonMatchList>(
      '/mentions/' +
        encodeURIComponent(id) +
        '/matches?' +
        new URLSearchParams({ limit: '20', offset: String(offset) }),
      { signal },
    );
  }
  wordSearch(body: WordSearchRequest, signal?: AbortSignal) {
    return this.request<WordSearchResponse>('/archive-search/words', {
      method: 'POST',
      body: JSON.stringify(body),
      headers: { 'Content-Type': 'application/json' },
      signal,
    });
  }
  archiveSearch(body: ArchiveSearchRequest, signal?: AbortSignal) {
    return this.request<ArchiveSearchResponse>('/archive-search', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal,
    });
  }
  searchPersons(body: PersonSearchRequest, signal?: AbortSignal) {
    return this.request<PersonSearchResult>('/matches/search', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal,
    });
  }
  indexMentions(after = '', signal?: AbortSignal) {
    return this.request<{ complete: boolean; next_after_page_id: string | null }>(
      '/matches/index?' + new URLSearchParams({ after_page_id: after, limit: '50' }),
      { method: 'POST', signal },
    );
  }
  matches(id: string, offset = 0, signal?: AbortSignal) {
    return this.request<MatchList>(
      '/mentions/' + encodeURIComponent(id) + '/matches?limit=20&offset=' + offset,
      { signal },
    );
  }
  match(id: string, signal?: AbortSignal) {
    return this.request<MatchDetail>('/matches/' + encodeURIComponent(id), { signal });
  }
  decideMatch(id: string, body: MatchDecision, signal?: AbortSignal) {
    return this.request('/matches/' + encodeURIComponent(id) + '/decision', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal,
    });
  }
  documents(kind: Kind | '', offset: number, signal?: AbortSignal, limit: 10 | 20 | 50 = 10) {
    const query = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    if (kind) query.set('kind', kind);
    return this.request<DocumentList>('/documents?' + query, { signal });
  }
  document(id: string, signal?: AbortSignal) {
    return this.request<Document>('/documents/' + encodeURIComponent(id), { signal });
  }
  jobs(id: string, signal?: AbortSignal) {
    return this.request<Job[]>('/documents/' + encodeURIComponent(id) + '/jobs', { signal });
  }
  job(id: string, signal?: AbortSignal) {
    return this.request<Job>('/jobs/' + encodeURIComponent(id), { signal });
  }
  image(documentId: string, pageId: string, signal?: AbortSignal) {
    return this.request<Blob>(
      '/documents/' +
        encodeURIComponent(documentId) +
        '/pages/' +
        encodeURIComponent(pageId) +
        '/image',
      { signal },
      true,
      'blob',
    );
  }
  results(documentId: string, offset = 0, signal?: AbortSignal) {
    return this.request<ResultList>(
      '/documents/' + encodeURIComponent(documentId) + '/results?limit=100&offset=' + offset,
      { signal },
    );
  }
  async allResults(documentId: string, signal?: AbortSignal) {
    const versions = new Map<string, Artifact>();
    let offset = 0;
    while (true) {
      const result = await this.results(documentId, offset, signal);
      for (const version of result.artifacts) versions.set(version.id, version);
      offset += result.artifacts.length;
      if (offset >= result.total) return [...versions.values()];
      if (!result.artifacts.length)
        throw new ApiError(409, 'История версий изменилась во время загрузки. Обновите её.');
    }
  }
  result(documentId: string, versionId: string, signal?: AbortSignal) {
    return this.request<Artifact>(
      '/documents/' + encodeURIComponent(documentId) + '/results/' + encodeURIComponent(versionId),
      { signal },
    );
  }
  correct(documentId: string, versionId: string, body: CorrectionRequest, signal?: AbortSignal) {
    return this.request<Artifact>(
      '/documents/' +
        encodeURIComponent(documentId) +
        '/results/' +
        encodeURIComponent(versionId) +
        '/corrections',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
        signal,
      },
    );
  }
  structured(documentId: string, signal?: AbortSignal) {
    return this.request<StructuredResult>(
      '/documents/' + encodeURIComponent(documentId) + '/structured',
      { signal },
    );
  }
  structuredHistory(documentId: string, pageId: string, offset = 0, signal?: AbortSignal) {
    const query = new URLSearchParams({ page_id: pageId, limit: '100', offset: String(offset) });
    return this.request<StructuredCorrectionList>(
      '/documents/' + encodeURIComponent(documentId) + '/structured/corrections?' + query,
      { signal },
    );
  }
  correctStructured(documentId: string, body: StructuredCorrectionRequest, signal?: AbortSignal) {
    return this.request<StructuredCorrection>(
      '/documents/' + encodeURIComponent(documentId) + '/structured/corrections',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
        signal,
      },
    );
  }
  processDocument(documentId: string, signal?: AbortSignal) {
    return this.request<Job>('/documents/' + encodeURIComponent(documentId) + '/process', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ kind: 'integration' }),
      signal,
    });
  }
  cancelSemantic(jobId: string, signal?: AbortSignal) {
    return this.request<Job>('/jobs/' + encodeURIComponent(jobId) + '/cancel', {
      method: 'POST',
      signal,
    });
  }
  retryJob(jobId: string, signal?: AbortSignal) {
    return this.request<Job>('/jobs/' + encodeURIComponent(jobId) + '/retry', {
      method: 'POST',
      signal,
    });
  }
  reprocess(documentId: string, inputVersionIds: string[], signal?: AbortSignal) {
    return this.request<Job>('/documents/' + encodeURIComponent(documentId) + '/reprocess', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ input_version_ids: inputVersionIds }),
      signal,
    });
  }
  previewGedcom(file: File, signal?: AbortSignal) {
    const body = new FormData();
    body.set('file', file);
    return this.request<GedcomPreview>('/documents/gedcom/preview', {
      method: 'POST',
      body,
      signal,
    });
  }
  confirmGedcom(body: FormData, signal?: AbortSignal) {
    return this.request<Document>('/documents/gedcom/confirm', { method: 'POST', body, signal });
  }
  previewTabular(file: File, signal?: AbortSignal) {
    const body = new FormData();
    body.set('file', file);
    return this.request<TabularPreview>('/documents/tabular/preview', {
      method: 'POST',
      body,
      signal,
    });
  }
  reviewTabular(body: FormData, signal?: AbortSignal) {
    return this.request<TabularReview>('/documents/tabular/review', {
      method: 'POST',
      body,
      signal,
    });
  }
  confirmTabular(body: FormData, signal?: AbortSignal) {
    return this.request<Document>('/documents/tabular/confirm', { method: 'POST', body, signal });
  }
  upload(data: FormData, documentId?: string, signal?: AbortSignal) {
    return this.request<Document | Page>(
      documentId ? '/documents/' + encodeURIComponent(documentId) + '/pages' : '/documents',
      { method: 'POST', body: data, signal },
    );
  }
}
export const api = new ApiClient();
