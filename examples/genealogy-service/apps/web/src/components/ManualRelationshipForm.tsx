import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { api, ApiError, errorText, isAbort } from '../api/client';
import type { ManualRelation, MentionCard, MentionList, Relation } from '../api/types';
import { useAuth } from '../auth/AuthProvider';
import { useDraftGuard } from '../navigation/DraftGuard';
import { relationTypes } from '../pages/Relationships';
import { ErrorBox } from './common';

function MentionPicker({
  title,
  value,
  onChange,
  generation,
}: {
  title: string;
  value: MentionCard | null;
  onChange: (value: MentionCard) => void;
  generation: number;
}) {
  const [q, setQ] = useState('');
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<MentionList | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    setData(null);
    setError('');
    const timer = setTimeout(() => {
      void api
        .mentions(q, offset, controller.signal)
        .then((value) => {
          if (!controller.signal.aborted) setData(value);
        })
        .catch((error) => {
          if (!isAbort(error)) setError(errorText(error));
        });
    }, 250);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [q, offset, generation]);
  return (
    <fieldset>
      <legend>{title}</legend>
      <label>
        Поиск упоминания
        <input
          maxLength={200}
          value={q}
          onChange={(e) => {
            setQ(e.target.value);
            setOffset(0);
          }}
        />
      </label>
      {value && (
        <p>
          Выбрано: {value.record.record.mention.name.value || 'Имя неизвестно'} · {value.mention_id}
        </p>
      )}
      {error && <ErrorBox message={error} />}
      {data && (
        <>
          <label>
            Упоминание
            <select
              aria-label={title}
              value={
                data.items.some((item) => item.mention_id === value?.mention_id)
                  ? value?.mention_id
                  : ''
              }
              onChange={(e) => {
                const card = data.items.find((item) => item.mention_id === e.target.value);
                if (card) onChange(card);
              }}
            >
              <option value="">Выберите запись</option>
              {data.items.map((item) => (
                <option key={item.mention_id} value={item.mention_id}>
                  {item.record.record.mention.name.value || 'Имя неизвестно'} · {item.document_id} ·{' '}
                  {item.mention_id}
                </option>
              ))}
            </select>
          </label>
          <button
            type="button"
            disabled={!offset}
            onClick={() => setOffset(Math.max(0, offset - 20))}
          >
            Назад по упоминаниям
          </button>
          <button
            type="button"
            disabled={offset + 20 >= data.total || offset >= 10000}
            onClick={() => setOffset(offset + 20)}
          >
            Ещё упоминания
          </button>
        </>
      )}
    </fieldset>
  );
}
export function ManualRelationshipForm({ onSaved }: { onSaved: () => void }) {
  const { user } = useAuth();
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
  const lock = useRef(false);
  const request = useRef<AbortController | null>(null);
  const pending = useRef<{ content: string; id: string } | null>(null);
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
    adoption !== 'unspecified'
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
          ? 'Индекс упоминаний обновлён. Автоматические отношения не вычислялись.'
          : 'Обработано 50 страниц. Нажмите ещё раз для следующих страниц.',
      );
      setGeneration((value) => value + 1);
    } catch (error) {
      if (!isAbort(error)) setError(errorText(error));
    } finally {
      lock.current = false;
      if (!request.current.signal.aborted) setBusy(false);
    }
  }
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!a || !b || lock.current || user?.role !== 'researcher') return;
    if (a.mention_id === b.mention_id) {
      setError('Выберите два разных упоминания.');
      return;
    }
    lock.current = true;
    setBusy(true);
    setError('');
    setSaved(null);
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
      onSaved();
    } catch (error) {
      if (!isAbort(error))
        setError(
          error instanceof ApiError && error.status === 409
            ? 'Данные изменились или такое ручное отношение уже существует. Обновите индекс и проверьте список. Введённые сведения сохранены в форме.'
            : errorText(error),
        );
    } finally {
      lock.current = false;
      if (!request.current.signal.aborted) setBusy(false);
    }
  }
  if (user?.role !== 'researcher') return null;
  return (
    <details className="panel relation-card">
      <summary>Добавить отношение вручную</summary>
      <p>
        Предварительное автоматическое предложение не требуется. Укажите два упоминания; направление
        — от родителя к ребёнку.
      </p>
      <button type="button" disabled={busy} onClick={() => void index()}>
        {cursor ? 'Индексировать следующие страницы' : 'Обновить индекс упоминаний'}
      </button>
      {indexNotice && <p role="status">{indexNotice}</p>}
      <form onSubmit={(event) => void submit(event)}>
        <MentionPicker
          title="Первый участник"
          value={a}
          onChange={(value) => {
            setA(value);
            setSource('');
          }}
          generation={generation}
        />
        <MentionPicker
          title="Второй участник"
          value={b}
          onChange={(value) => {
            setB(value);
            setSource('');
          }}
          generation={generation}
        />
        <label>
          Тип ручного отношения
          <select value={kind} onChange={(e) => setKind(e.target.value as typeof kind)}>
            {Object.entries(relationTypes).map(([key, value]) => (
              <option key={key} value={key}>
                {value}
              </option>
            ))}
          </select>
        </label>
        {kind === 'parent' && (
          <label>
            Происхождение родительства
            <select
              value={parentage}
              onChange={(e) => setParentage(e.target.value as typeof parentage)}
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
              onChange={(e) => setAdoption(e.target.value as typeof adoption)}
            >
              <option value="unspecified">Не уточнено</option>
              <option value="explicit_adoption">Явное усыновление</option>
              <option value="foster_term">Термин «приёмный», без юридического вывода</option>
            </select>
          </label>
        )}
        <label>
          {kind === 'spouse'
            ? 'Дата брака / начало периода (YYYY, YYYY-MM, YYYY-MM-DD)'
            : 'Дата/период исходной записи (сохраняется в комментарии)'}
          <input
            value={period}
            maxLength={1000}
            pattern={kind === 'spouse' ? '[0-9]{4}(-[0-9]{2})?(-[0-9]{2})?' : undefined}
            onChange={(e) => setPeriod(e.target.value)}
          />
        </label>
        {kind === 'spouse' && (
          <>
            <label>
              Точность даты
              <select
                value={precision}
                onChange={(e) => setPrecision(e.target.value as typeof precision)}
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
                  required={!!period}
                  pattern="[0-9]{4}(-[0-9]{2})?(-[0-9]{2})?"
                  value={end}
                  onChange={(e) => setEnd(e.target.value)}
                />
              </label>
            )}
          </>
        )}
        <label>
          Утверждение / известный источник
          <textarea
            required
            maxLength={4000}
            value={assertion}
            onChange={(e) => setAssertion(e.target.value)}
          />
        </label>
        <label>
          Комментарий
          <textarea maxLength={2500} value={comment} onChange={(e) => setComment(e.target.value)} />
        </label>
        <label>
          Цитируемая страница
          <select value={source} onChange={(e) => setSource(e.target.value)}>
            <option value="">Без архивной цитаты — ручное исследовательское утверждение</option>
            {[...new Set([a?.page_id, b?.page_id].filter((id): id is string => !!id))].map((id) => (
              <option key={id} value={id}>
                {id}
              </option>
            ))}
          </select>
        </label>
        <p className="muted">
          Исторические противоречия не удаляются. Ручное утверждение хранится отдельно от
          автоматических результатов; оценки алгоритма для него нет.
        </p>
        {error && <ErrorBox message={error} />}
        <button className="primary" disabled={busy || !a || !b || !assertion.trim()}>
          Сохранить ручное отношение
        </button>
        {saved && (
          <div role="status">
            <Link className="text-button" to={'/relationships/' + encodeURIComponent(saved.id)}>
              Ручное отношение сохранено. Открыть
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
