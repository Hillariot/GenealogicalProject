import { useEffect, useRef, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { api, ApiError, errorText, isAbort } from '../api/client';
import {
  archiveLink,
  filterParams,
  restoreFilters,
  searchRequest,
  sourcePath,
  type SearchFilters,
  type ArchiveSearchRequest,
  type ArchiveSearchResponse,
  type ArchiveSearchHit,
} from '../api/archiveSearch';
import type { Document } from '../api/types';
import { useAuth } from '../auth/AuthProvider';
import { ArchiveLine, ErrorBox, kinds } from '../components/common';

type Snapshot = {
  filters: SearchFilters;
  owner: string;
  query: ArchiveSearchRequest;
  response: ArchiveSearchResponse;
  documents: Record<string, Document>;
  cursors: (string | null)[];
  page: number;
};
function Hit({ hit, document }: { hit: ArchiveSearchHit; document?: Document }) {
  const e = hit.evidence;
  const archiveUrl = archiveLink(e.source_url);
  const page = document?.pages.find((p) => p.id === e.page_id);
  return (
    <article className="panel relation-card search-hit">
      <p className="eyebrow">
        {e.kind === 'ocr_text' ? 'СОВПАДЕНИЕ В OCR' : 'ИЗВЛЕЧЁННОЕ УПОМИНАНИЕ'}
      </p>
      <h2>{e.original_name || 'Личность ещё не установлена'}</h2>
      <p>Релевантность: {hit.relevance.score.toFixed(1)} из 100. Это не вероятность тождества.</p>
      <blockquote className="preserve">{e.quote}</blockquote>
      <h3>{document?.title || 'Документ ' + e.document_id}</h3>
      {document?.description && <p>{document.description}</p>}
      <p>
        Страница {page?.page_number ?? e.page_id}
        {page?.archive_sheet ? ' · лист ' + page.archive_sheet : ''}
      </p>
      {!document && (
        <p className="warning">
          Описание документа не загрузилось. Реквизиты цитируемого источника приведены ниже.
        </p>
      )}
      <p>
        {e.archive_description && Object.values(e.archive_description).some(Boolean) ? (
          Object.entries(e.archive_description)
            .filter(([, v]) => v != null)
            .map(([k, v]) => k + ': ' + v)
            .join(' · ')
        ) : (
          <ArchiveLine archive={document?.archive_reference ?? null} />
        )}
      </p>
      <p className="footnote">
        Источник: {e.source_id} · Версия текста: {e.input_version_id}
      </p>
      {!e.current && (
        <p className="warning">
          Результат устарел. Откроется соответствующая историческая версия OCR.
        </p>
      )}
      <details>
        <summary>Обоснование релевантности</summary>
        {(['positives', 'negatives', 'missing', 'uncertain'] as const).map((key) => (
          <div key={key}>
            <h4>
              {
                {
                  positives: 'Совпадения',
                  negatives: 'Противоречия',
                  missing: 'Недостаточно сведений',
                  uncertain: 'Неопределённость',
                }[key]
              }
            </h4>
            <ul>
              {hit.relevance[key]?.map((factor, i) => (
                <li key={i}>{factor.description}</li>
              ))}
            </ul>
          </div>
        ))}
      </details>
      <div className="relation-actions">
        {archiveUrl && (
          <a href={archiveUrl} target="_blank" rel="noreferrer noopener">
            Архивный источник
          </a>
        )}
        <Link to={sourcePath(e)} state={{ searchEvidence: e }}>
          Открыть документ и цитируемый OCR
        </Link>
        {e.mention_id && (
          <Link to={'/mentions/' + encodeURIComponent(e.mention_id)}>Детали упоминания</Link>
        )}
        {e.current && e.mention_id && hit.match_review.state === 'mention_pair_review' && (
          <Link to={'/persons/' + encodeURIComponent(e.mention_id) + '/matches'}>
            Проверить сохранённые соответствия
          </Link>
        )}
      </div>
      {hit.match_review.state === 'ocr_only' ? (
        <p>
          Личность ещё не установлена: сначала требуется выделение или проверка упоминания в
          документе. Подтверждение доступно только для реальной пары упоминаний.
        </p>
      ) : (
        <p>
          Решение принимается в карточке реальной пары после проверки оснований и текущей ревизии.
          {!e.current && ' Сначала проверьте актуальные упоминания.'}
        </p>
      )}
    </article>
  );
}
export function ArchiveSearch() {
  const { user } = useAuth();
  const location = useLocation();
  const navigate = useNavigate();
  const [filters, setFilters] = useState(() =>
    restoreFilters(new URLSearchParams(location.search)),
  );
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [conflict, setConflict] = useState(false);
  const pending = useRef<AbortController | null>(null);
  const lock = useRef(false);
  const last = useRef<{
    query: ArchiveSearchRequest;
    cursors: (string | null)[];
    page: number;
    filters: SearchFilters;
  } | null>(null);
  useEffect(() => {
    pending.current?.abort();
    lock.current = false;
    setBusy(false);
    setError('');
    setConflict(false);
    setFilters(restoreFilters(new URLSearchParams(location.search)));
    const stored = location.state?.archiveSearch as Snapshot | undefined;
    setSnapshot(stored && stored.owner === user?.id && user?.role === 'researcher' ? stored : null);
  }, [location.key, user?.id, user?.role]);
  useEffect(() => () => pending.current?.abort(), []);
  const field = (key: keyof SearchFilters, label: string, maxLength = 512) => (
    <label>
      {label}
      <input
        name={key}
        value={filters[key]}
        maxLength={maxLength}
        onChange={(e) => setFilters((f) => ({ ...f, [key]: e.target.value }))}
      />
    </label>
  );
  const select = (key: keyof SearchFilters, label: string, options: Record<string, string>) => (
    <label>
      {label}
      <select
        name={key}
        value={filters[key]}
        onChange={(e) => setFilters((f) => ({ ...f, [key]: e.target.value }))}
      >
        {Object.entries(options).map(([value, text]) => (
          <option key={value} value={value}>
            {text}
          </option>
        ))}
      </select>
    </label>
  );
  const requirement = { preferred: 'Предпочтительно', required: 'Обязательно' };
  const semantics = { birth: 'Рождение', death: 'Смерть', event: 'Событие', document: 'Документ' };
  async function execute(
    query: ArchiveSearchRequest,
    cursors: (string | null)[] = [null],
    page = 0,
    submittedFilters = filters,
  ) {
    if (lock.current || user?.role !== 'researcher') return;
    lock.current = true;
    const controller = new AbortController();
    pending.current = controller;
    last.current = { query, cursors, page, filters: submittedFilters };
    setBusy(true);
    setError('');
    setConflict(false);
    setSnapshot(null);
    try {
      const response = await api.archiveSearch(
        { ...query, cursor: cursors[page] ?? undefined },
        controller.signal,
      );
      const ids = [...new Set(response.items.map((hit) => hit.evidence.document_id))];
      const docs = await Promise.allSettled(ids.map((id) => api.document(id, controller.signal)));
      if (controller.signal.aborted) return;
      const documents: Record<string, Document> = {};
      docs.forEach((result, i) => {
        if (result.status === 'fulfilled') documents[ids[i]] = result.value;
      });
      const state: Snapshot = {
        owner: user.id,
        query,
        response,
        documents,
        cursors,
        page,
        filters: submittedFilters,
      };
      navigate(
        { pathname: '/search', search: '?' + filterParams(submittedFilters) },
        { replace: true, state: { archiveSearch: state } },
      );
    } catch (e) {
      if (controller.signal.aborted || isAbort(e)) return;
      const changed = e instanceof ApiError && e.status === 409;
      setConflict(changed);
      setError(
        changed
          ? 'Поисковая выборка изменилась. Начните поиск заново без старого курсора.'
          : e instanceof ApiError && e.status === 422
            ? 'Проверьте критерии: даты, идентификаторы и режим поиска. При слишком широком запросе уточните условия.'
            : errorText(e),
      );
    } finally {
      if (!controller.signal.aborted) {
        lock.current = false;
        setBusy(false);
      }
    }
  }
  if (user?.role !== 'researcher')
    return (
      <>
        <h1>Поиск по историческим документам</h1>
        <p>
          Поиск доступен исследователю согласно правам доступа. Наблюдатель может просматривать
          документы и сохранённые соответствия.
        </p>
        <Link to="/documents">Открыть каталог документов</Link>
      </>
    );
  return (
    <>
      <header className="page-heading">
        <div>
          <p className="eyebrow">ИСТОЧНИКИ И СВИДЕТЕЛЬСТВА</p>
          <h1>Поиск по историческим документам</h1>
          <p className="muted">
            Ищите по исходному тексту, имени и известным сведениям. Достаточно одного критерия.
          </p>
        </div>
      </header>
      <form
        className="panel form-panel archive-search-form"
        onSubmit={(event) => {
          event.preventDefault();
          if (lock.current) return;
          try {
            void execute(searchRequest(filters));
          } catch (e) {
            last.current = null;
            setConflict(false);
            setError(errorText(e));
          }
        }}
      >
        <fieldset disabled={busy}>
          <legend>Основные критерии</legend>
          <label>
            Текст документа
            <textarea
              name="text"
              rows={2}
              maxLength={10000}
              value={filters.text}
              onChange={(e) => setFilters((f) => ({ ...f, text: e.target.value }))}
            />
          </label>
          <div className="search-fields">
            {field('surname', 'Фамилия', 64)}
            {field('given_name', 'Имя', 64)}
            {field('patronymic', 'Отчество', 64)}
          </div>
          <label>
            Варианты написания — каждый с новой строки
            <textarea
              name="spellings"
              rows={2}
              maxLength={2056}
              value={filters.spellings}
              onChange={(e) => setFilters((f) => ({ ...f, spellings: e.target.value }))}
            />
          </label>
          {select('mode', 'Режим поиска', {
            normal: 'С учётом исторического написания',
            exact: 'Точный',
            fuzzy: 'Нечёткий — только ФИО',
          })}
          <p className="footnote">
            Нечёткий режим применяется к имени. Для текста используется обычный поиск.
          </p>
          <details>
            <summary>Дополнительные фильтры</summary>
            <div className="search-fields">
              {select('precision', 'Точность даты', {
                exact: 'Точная дата',
                approximate: 'Приблизительно (±3 года)',
                range: 'Период',
              })}
              {field('date', 'Дата или начало периода')}
              {field('date_to', 'Конец периода')}
              {select('semantic', 'Тип даты', semantics)}
              {select('calendar', 'Календарь', {
                unknown: 'Неизвестен',
                julian: 'Юлианский',
                gregorian: 'Григорианский',
              })}
              {select('date_required', 'Условие даты', requirement)}
              {field('place', 'Место')}
              {select('place_semantic', 'Тип места', { ...semantics, residence: 'Проживание' })}
              {select('place_required', 'Условие места', requirement)}
              {field('relative', 'ID упоминания родственника', 200)}
              {select('role', 'Роль известного родственника', {
                parent: 'Родитель',
                child: 'Ребёнок',
                spouse: 'Супруг / супруга',
                sibling: 'Брат / сестра',
                adoptive_parent: 'Приёмный родитель',
                adoptive_child: 'Приёмный ребёнок',
              })}
              {select('relative_required', 'Условие родства', requirement)}
              {select('kind', 'Вид документа', { '': 'Любой', ...kinds })}
              {field('source', 'ID источника', 200)}
              {field('document', 'ID документа', 200)}
              {field('repository', 'Архив')}
              {field('fond', 'Фонд')}
              {field('inventory', 'Опись')}
              {field('file', 'Дело')}
              {select('stale', 'Актуальность', {
                false: 'Только актуальные',
                true: 'Включая исторические версии',
              })}
            </div>
            <p className="footnote">
              Родственник задаётся ID реального упоминания. Учитываются подтверждённые связи. Даты,
              места и родство по умолчанию предпочтительны: отсутствие сведений не исключает
              результат.
            </p>
          </details>
          <div className="search-fields">
            {select('sort', 'Сортировка', { score_desc: 'По релевантности' })}
            {select('limit', 'Результатов на странице', { '10': '10', '20': '20', '50': '50' })}
          </div>
          <button className="primary" type="submit">
            Найти в архиве
          </button>
        </fieldset>
      </form>
      {busy && <p role="status">Ищем в исторических документах…</p>}
      {error && (
        <ErrorBox
          message={error}
          retry={
            !busy && !conflict && last.current
              ? () => {
                  const l = last.current!;
                  void execute(l.query, l.cursors, l.page, l.filters);
                }
              : undefined
          }
        />
      )}
      {conflict && (
        <button
          disabled={busy}
          onClick={() => {
            if (last.current) void execute(last.current.query, [null], 0, last.current.filters);
          }}
        >
          Начать поиск заново
        </button>
      )}
      {snapshot && (
        <section aria-label="Результаты поиска" aria-busy={busy}>
          <p role="status">
            Совпадений в выборке: {snapshot.response.matched_in_pool}. Страница {snapshot.page + 1}.
          </p>
          <p className={snapshot.response.truncated ? 'warning' : 'muted'}>
            {snapshot.response.truncated
              ? 'Выборка ограничена. Уточните критерии: за пределами пула могут быть другие результаты.'
              : 'Поиск в ограниченной выборке; общее число совпадений во всём архиве не вычисляется.'}
          </p>
          {!snapshot.response.items.length && (
            <div className="panel relation-card">
              <h2>Ничего не найдено</h2>
              <p>Измените критерии или попробуйте другой вариант написания.</p>
            </div>
          )}
          {snapshot.response.items.map((hit) => (
            <Hit
              key={hit.hit_id}
              hit={hit}
              document={snapshot.documents[hit.evidence.document_id]}
            />
          ))}
          <nav className="pagination" aria-label="Страницы результатов поиска">
            <button
              disabled={busy || snapshot.page === 0}
              onClick={() =>
                void execute(snapshot.query, snapshot.cursors, snapshot.page - 1, snapshot.filters)
              }
            >
              Предыдущая страница
            </button>
            <span>Страница {snapshot.page + 1}</span>
            <button
              disabled={busy || !snapshot.response.has_more || !snapshot.response.next_cursor}
              onClick={() =>
                void execute(
                  snapshot.query,
                  [...snapshot.cursors.slice(0, snapshot.page + 1), snapshot.response.next_cursor],
                  snapshot.page + 1,
                  snapshot.filters,
                )
              }
            >
              Следующая страница
            </button>
          </nav>
        </section>
      )}
    </>
  );
}
