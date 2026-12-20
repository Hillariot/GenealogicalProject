import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { api, ApiError, errorText, isAbort } from '../api/client';
import type { ManualRelation, MentionCard, Relation } from '../api/types';
import { useAuth } from '../auth/AuthProvider';
import { useDraftGuard } from '../navigation/DraftGuard';
import { relationTypes, participantTitles } from '../relationships/presentation';
import { PersonPicker, personSourceLabel, usePersonDocuments } from '../persons/PersonPicker';
import { ArchiveLine, ErrorBox } from './common';

export function ManualRelationshipForm({
  onSaved,
  openRequest = 0,
}: {
  onSaved: () => void;
  openRequest?: number;
}) {
  const { user } = useAuth();
  const disclosure = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    if (openRequest && disclosure.current) {
      disclosure.current.open = true;
      disclosure.current.querySelector('summary')?.focus();
      disclosure.current.scrollIntoView?.({ block: 'start', behavior: 'smooth' });
    }
  }, [openRequest]);
  const guard = useDraftGuard();
  const [a, setA] = useState<MentionCard | null>(null);
  const [b, setB] = useState<MentionCard | null>(null);
  const [kind, setKind] = useState<ManualRelation['relationship']['kind']>('parent');
  const [parentage, setParentage] = useState<'unknown' | 'biological'>('unknown');
  const [adoption, setAdoption] = useState<'unspecified' | 'explicit_adoption' | 'foster_term'>(
    'unspecified',
  );
  const [period, setPeriod] = useState('');
  const [precision, setPrecision] = useState<'exact' | 'approximate' | 'range'>('exact');
  const [end, setEnd] = useState('');
  const [assertion, setAssertion] = useState('');
  const [comment, setComment] = useState('');
  const [source, setSource] = useState('');
  const [error, setError] = useState('');
  const [saved, setSaved] = useState<Relation | null>(null);
  const [busy, setBusy] = useState(false);
  const [generation, setGeneration] = useState(0);
  const [cursor, setCursor] = useState('');
  const [indexNotice, setIndexNotice] = useState('');
  const [advanced, setAdvanced] = useState(false);
  const [validation, setValidation] = useState(0);
  const invalid = useRef<HTMLElement | null>(null);
  const lock = useRef(false);
  const request = useRef<AbortController | null>(null);
  const pending = useRef<{ content: string; id: string } | null>(null);
  const selected = [a, b].filter((row): row is MentionCard => !!row);
  const sources = usePersonDocuments(selected);
  const documents = sources.data?.documents || {};
  const sourceRows = [...new Map(selected.map((row) => [row.page_id, row])).values()];
  const sourceRow = sourceRows.find((row) => row.page_id === source);
  const titles = participantTitles(kind);
  const dirty = !!(
    a ||
    b ||
    assertion ||
    comment ||
    period ||
    end ||
    source ||
    kind !== 'parent' ||
    parentage !== 'unknown' ||
    adoption !== 'unspecified' ||
    precision !== 'exact'
  );
  useEffect(() => {
    guard.track('manual-relationship', dirty);
  }, [dirty, guard.track]);
  useEffect(
    () => () => {
      guard.track('manual-relationship', false);
      request.current?.abort();
    },
    [guard.track],
  );
  useEffect(() => {
    invalid.current?.focus();
  }, [validation]);
  function clear() {
    setA(null);
    setB(null);
    setAssertion('');
    setComment('');
    setPeriod('');
    setEnd('');
    setSource('');
    setKind('parent');
    setParentage('unknown');
    setAdoption('unspecified');
    setPrecision('exact');
  }
  useEffect(() => {
    clear();
  }, [guard.discardRevision]);
  async function index() {
    if (lock.current || user?.role !== 'researcher') return;
    lock.current = true;
    setBusy(true);
    setError('');
    request.current = new AbortController();
    try {
      const result = await api.indexMentions(cursor, request.current.signal);
      setCursor(result.next_after_page_id || '');
      setIndexNotice(
        result.complete
          ? 'Список людей обновлён. Автоматические связи не пересчитывались.'
          : 'Добавлены сведения с 50 страниц. Продолжите обновление списка для следующих страниц.',
      );
      setGeneration((value) => value + 1);
    } catch (error) {
      if (!isAbort(error)) setError(errorText(error));
    } finally {
      lock.current = false;
      if (!request.current.signal.aborted) setBusy(false);
    }
  }
  function problem(message: string, field: HTMLElement | null, expand = false) {
    setError(message);
    invalid.current = field;
    if (expand) setAdvanced(true);
    setValidation((value) => value + 1);
  }
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (lock.current || user?.role !== 'researcher') return;
    setSaved(null);
    const form = event.currentTarget;
    if (!a || !b) {
      problem(
        'Выберите обоих участников из списка.',
        form.querySelector(!a ? '#manual-subject-search' : '#manual-object-search'),
      );
      return;
    }
    if (a.mention_id === b.mention_id || (a.person_id && a.person_id === b.person_id)) {
      problem(
        'Выберите двух разных людей. Два упоминания одной установленной личности не создают связь человека с самим собой.',
        form.querySelector('#manual-object-choice'),
      );
      return;
    }
    if (!a.current || !b.current) {
      setError(
        'Сведения выбранного человека устарели. Обновите список и выберите актуальную запись.',
      );
      return;
    }
    if (!assertion.trim()) {
      problem(
        'Укажите основание связи: что известно об отношении и откуда получены сведения.',
        form.querySelector('#manual-assertion'),
      );
      return;
    }
    if (!form.checkValidity()) {
      const field = form.querySelector<HTMLElement>(
        'input:invalid, select:invalid, textarea:invalid',
      );
      problem(
        'Проверьте заполнение полей. Для даты используйте год, год-месяц или год-месяц-день; для периода укажите обе границы.',
        field,
        !!field?.closest('#manual-advanced'),
      );
      return;
    }
    lock.current = true;
    setBusy(true);
    setError('');
    request.current = new AbortController();
    const dated = kind === 'spouse' && !!period.trim();
    const body = {
      subject_mention_id: a.mention_id,
      object_mention_id: b.mention_id,
      relationship: {
        kind,
        marital_status: 'unspecified' as const,
        parentage: kind === 'parent' ? parentage : ('unknown' as const),
        adoption_basis: kind === 'adoptive_parent' ? adoption : ('unspecified' as const),
        date: dated
          ? {
              precision,
              value: precision === 'range' ? null : period.trim(),
              earliest: precision === 'range' ? period.trim() : null,
              latest: precision === 'range' ? end.trim() : null,
              original: precision === 'range' ? period + ' — ' + end : period,
              calendar: 'unknown' as const,
            }
          : { precision: 'unknown' as const, value: null, calendar: 'unknown' as const },
      },
      assertion,
      comment:
        [comment, kind !== 'spouse' && period ? 'Дата/период исходной записи: ' + period : '']
          .filter(Boolean)
          .join('\n') || null,
      source_page_id: source || null,
    };
    const content = JSON.stringify(body);
    if (pending.current?.content !== content)
      pending.current = { content, id: crypto.randomUUID() };
    try {
      const result = await api.manualRelation(
        { ...body, request_id: pending.current.id },
        request.current.signal,
      );
      setSaved(result);
      pending.current = null;
      guard.track('manual-relationship', false);
      clear();
      onSaved();
    } catch (error) {
      if (!isAbort(error))
        setError(
          error instanceof ApiError && error.status === 409
            ? 'Сведения изменились или такая связь уже существует. Обновите список и проверьте участников. Введённые сведения сохранены в форме.'
            : error instanceof ApiError && error.status === 422
              ? 'Не удалось сохранить связь. Проверьте участников, направление, даты и источник. Сервер не принял сведения; введённые значения сохранены.'
              : errorText(error),
        );
    } finally {
      lock.current = false;
      if (!request.current.signal.aborted) setBusy(false);
    }
  }
  if (user?.role !== 'researcher') return null;
  return (
    <details
      ref={disclosure}
      className="panel relation-card manual-relationship"
      id="manual-relationship"
    >
      <summary>Добавить связь вручную</summary>
      <p>
        Выберите две записи о людях и укажите, откуда известно об их родстве. Поля со знаком *
        обязательны.
      </p>
      <div className="relation-actions">
        <button type="button" disabled={busy} onClick={() => void index()}>
          {cursor ? 'Продолжить обновление списка людей' : 'Обновить список людей'}
        </button>
      </div>
      {indexNotice && <p role="status">{indexNotice}</p>}
      <div className="relation-actions" role="group" aria-label="Режим добавления связи">
        <button
          type="button"
          disabled={busy}
          aria-pressed={!advanced}
          onClick={() => setAdvanced(false)}
        >
          Простой режим
        </button>
        <button
          type="button"
          disabled={busy}
          aria-pressed={advanced}
          aria-controls="manual-advanced"
          onClick={() => setAdvanced(true)}
        >
          Расширенный режим
        </button>
      </div>
      {!advanced &&
        (comment || period || parentage !== 'unknown' || adoption !== 'unspecified') && (
          <p className="muted">
            Дополнительные сведения сохранены и будут отправлены вместе со связью.
          </p>
        )}
      <form
        onSubmit={(event) => void submit(event)}
        noValidate
        aria-label="Добавление родственной связи"
      >
        <fieldset disabled={busy} className="manual-fields">
          <legend className="visually-hidden">Сведения о связи</legend>
          <label>
            Тип родственной связи *
            <select value={kind} onChange={(event) => setKind(event.target.value as typeof kind)}>
              {Object.entries(relationTypes).map(([key, label]) => (
                <option key={key} value={key}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <p className="muted">
            {kind === 'parent' || kind === 'adoptive_parent'
              ? 'Направление: от родителя к ребёнку. Выберите родителя первым.'
              : 'Порядок участников не меняет смысл этой связи.'}
          </p>
          <div className="manual-participants">
            <PersonPicker
              id="manual-subject"
              title={titles[0]}
              value={a}
              required
              currentOnly
              generation={generation}
              onChange={(value) => {
                setA(value);
                if (source && source !== value?.page_id && source !== b?.page_id) setSource('');
              }}
            />
            <PersonPicker
              id="manual-object"
              title={titles[1]}
              value={b}
              required
              currentOnly
              generation={generation}
              onChange={(value) => {
                setB(value);
                if (source && source !== value?.page_id && source !== a?.page_id) setSource('');
              }}
            />
          </div>
          <label htmlFor="manual-assertion">Основание связи / известный источник *</label>
          <textarea
            id="manual-assertion"
            required
            maxLength={4000}
            value={assertion}
            aria-describedby="manual-assertion-help"
            placeholder="Какая связь известна и в каком документе или исследовании она указана"
            onChange={(event) => setAssertion(event.target.value)}
          />
          <p className="muted" id="manual-assertion-help">
            Основание обязательно в обоих режимах. Без выбранной архивной страницы связь сохраняется
            как исследовательское утверждение и не считается архивным доказательством.
          </p>
          <label>
            Страница документа-источника
            <select value={source} onChange={(event) => setSource(event.target.value)}>
              <option value="">Без архивной страницы — исследовательское утверждение</option>
              {sourceRows.map((row, index) => (
                <option key={row.page_id} value={row.page_id}>
                  {personSourceLabel(row, documents[row.document_id])} · источник {index + 1}
                </option>
              ))}
            </select>
          </label>
          <p className="muted">
            Можно выбрать страницу одного из участников. Система проверит её и сохранит исходную
            цитату и версии доказательств.
          </p>
          <div id="manual-advanced" hidden={!advanced}>
            <h3>Дополнительные сведения</h3>
            {kind === 'parent' && (
              <label>
                Происхождение родительства
                <select
                  value={parentage}
                  onChange={(event) => setParentage(event.target.value as typeof parentage)}
                >
                  <option value="unknown">Не установлено</option>
                  <option value="biological">Явно биологическое</option>
                </select>
              </label>
            )}
            {kind === 'adoptive_parent' && (
              <label>
                Основание усыновления
                <select
                  value={adoption}
                  onChange={(event) => setAdoption(event.target.value as typeof adoption)}
                >
                  <option value="unspecified">Не уточнено</option>
                  <option value="explicit_adoption">Явное усыновление</option>
                  <option value="foster_term">Термин «приёмный», без юридического вывода</option>
                </select>
              </label>
            )}
            <label>
              {kind === 'spouse'
                ? 'Дата брака / начало периода'
                : 'Дата или период исходной записи (в комментарии)'}
              <input
                name="manual-date"
                value={period}
                maxLength={1000}
                placeholder={
                  kind === 'spouse' ? 'Например, 1860 или 1860-05-12' : 'Например, около 1860 года'
                }
                pattern={kind === 'spouse' ? '[0-9]{4}(-[0-9]{2})?(-[0-9]{2})?' : undefined}
                onChange={(event) => setPeriod(event.target.value)}
              />
            </label>
            {kind === 'spouse' && (
              <>
                <label>
                  Точность даты
                  <select
                    value={precision}
                    onChange={(event) => setPrecision(event.target.value as typeof precision)}
                  >
                    <option value="exact">Точно</option>
                    <option value="approximate">Приблизительно</option>
                    <option value="range">Период</option>
                  </select>
                </label>
                {precision === 'range' && (
                  <label>
                    Конец периода
                    <input
                      name="manual-date-end"
                      required={!!period}
                      pattern="[0-9]{4}(-[0-9]{2})?(-[0-9]{2})?"
                      value={end}
                      onChange={(event) => setEnd(event.target.value)}
                    />
                  </label>
                )}
              </>
            )}
            <label>
              Комментарий
              <textarea
                maxLength={2500}
                value={comment}
                onChange={(event) => setComment(event.target.value)}
              />
            </label>
            <h3>Архивные реквизиты выбранной страницы</h3>
            {sourceRow ? (
              documents[sourceRow.document_id] ? (
                <ArchiveLine archive={documents[sourceRow.document_id].archive_reference ?? null} />
              ) : (
                <p className="muted">Реквизиты выбранной страницы пока не загружены.</p>
              )
            ) : (
              <p className="muted">
                Выберите страницу источника в основном разделе формы. Реквизиты берутся из её
                документа; дополнительные пояснения можно сохранить в комментарии.
              </p>
            )}
          </div>
          {sources.data?.failed && (
            <p className="warning">
              Названия некоторых документов недоступны.{' '}
              <button type="button" className="text-button" onClick={sources.retry}>
                Повторить загрузку источников
              </button>
            </p>
          )}
          <p className="muted">
            Исторические противоречия сохраняются. Для ручной связи оценка алгоритма отсутствует.
            Несколько браков и дети от разных супругов добавляются отдельными связями.
          </p>
        </fieldset>
        {error && <ErrorBox message={error} />}
        <button type="submit" className="primary" disabled={busy}>
          {busy ? 'Сохраняем связь…' : 'Сохранить связь'}
        </button>
        {saved && (
          <div role="status">
            <Link className="text-button" to={'/relationships/' + encodeURIComponent(saved.id)}>
              Связь сохранена. Открыть
            </Link>
            {Array.isArray(saved.result.warnings) &&
              saved.result.warnings.map((warning, index) => (
                <p className="warning" key={index}>
                  {String(warning)}
                </p>
              ))}
          </div>
        )}
      </form>
    </details>
  );
}
