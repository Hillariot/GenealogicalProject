export const officialOpenListSearch =
  'https://ru.openlist.wiki/Special:OlSearch?olsearch-advform=1';

const errors: Record<string, string> = {
  unsupported_query: 'Источник не поддерживает указанные параметры поиска.',
  unavailable: 'Источник временно недоступен. Попробуйте позже.',
  timeout: 'Источник не ответил за отведённое время.',
  rate_limited: 'Источник ограничил частоту обращений. Повторите позже.',
  maxlag: 'Источник временно перегружен. Повторите позже.',
  forbidden: 'Источник ограничил доступ к этому действию.',
  not_found: 'Карточка не найдена в источнике.',
  revision_unavailable: 'Запрошенная редакция недоступна. Проверьте карточку и её редакцию.',
  invalid_response: 'Не удалось проверить полученные сведения источника.',
  api_error: 'Источник вернул ошибку. Попробуйте позже.',
};

export function searchDisabled(issue: { upstream_code?: unknown }) {
  return (
    issue.upstream_code === 'search-text-disabled' ||
    issue.upstream_code === 'search-title-disabled'
  );
}

export function openListError(issue: {
  code?: unknown;
  upstream_code?: unknown;
  error?: unknown;
  retry_after_seconds?: unknown;
}) {
  if (searchDisabled(issue))
    return 'Стандартный программный поиск отключён источником. Используйте официальный поиск и откройте найденную карточку по ссылке.';
  if (issue.error === 'Open List adapter is not configured')
    return 'Интеграция «Открытый список» отключена администратором. Доступен поиск на официальном сайте.';
  if (issue.error === 'Open List is busy; retry later')
    return 'Достигнут предел одновременных обращений к интеграции. Повторите позже.';
  const message =
    (typeof issue.code === 'string' && errors[issue.code]) ||
    'Не удалось выполнить обращение к «Открытому списку». Проверьте параметры или повторите позже.';
  return typeof issue.retry_after_seconds === 'number' &&
    Number.isFinite(issue.retry_after_seconds) &&
    issue.retry_after_seconds >= 0
    ? `${message} Повтор возможен через ${Math.ceil(issue.retry_after_seconds)} с.`
    : message;
}

const limitations: Record<string, string> = {
  'Candidates are unverified; semantic criteria require page-content review':
    'Кандидаты требуют проверки. Биографические критерии нужно сверить с содержанием карточки.',
  'Retrieval failed; remaining source reads were stopped':
    'Получение записей прервано из-за ошибки источника.',
  'Scores rank only this bounded retrieved pool; all identities require researcher review':
    'Оценка относится к полученной ограниченной выборке. Тождество людей устанавливает исследователь.',
  'Content-call budget reached; ranking covers only parsed candidates':
    'Достигнут лимит чтения карточек. Оценены доступные разобранные записи.',
  'Some pages have unsupported, ambiguous or malformed subjects':
    'Часть карточек не удалось однозначно отнести к одному человеку.',
  'Upstream restriction or outage; remaining source reads stopped':
    'Оставшиеся обращения остановлены из-за недоступности или ограничения источника.',
  'Output limit reached after ranking the parsed pool':
    'Достигнут предел числа показываемых результатов.',
  'Spelling/context expansion was limited by max_queries':
    'Число вариантов поискового запроса ограничено.',
  'Inspected-hit budget reached': 'Достигнут лимит проверяемых результатов.',
  'Candidate limit reached before exhausting the search plan':
    'Достигнут лимит кандидатов до окончания поиска.',
  'Search page-call budget reached': 'Достигнут лимит обращений к поиску источника.',
};

export function openListLimitation(message: string) {
  return (
    limitations[message] ||
    'Есть дополнительное ограничение обработки сведений источника. Требуется проверка карточки.'
  );
}

const reasons: Record<string, string> = {
  'C-01 normalized spelling correspondence; identity unassessed':
    'Совпало нормализованное написание имени. Тождество не установлено.',
  'C-01 direct dictionary variant; identity unassessed':
    'Найден словарный вариант имени. Тождество не установлено.',
  'Insufficient or hypothetical spelling correspondence':
    'Возможный вариант написания требует проверки.',
  'Different explicit name values retained for review': 'Имена различаются, требуется проверка.',
  'An explicitly supplied full alternative matches structured name values':
    'Совпал указанный альтернативный вариант полного имени.',
  'No matching explicit full name; title order is not guessed':
    'Нет совпадающего полного имени в структурированных сведениях.',
  'Date has no comparable numeric interval': 'Нет сравнимого диапазона дат.',
  'Different calendars; no implicit conversion': 'Разные календари, требуется проверка дат.',
  'Calendar unspecified; numeric overlap is provisional':
    'Календарь не указан, совпадение дат предварительное.',
  'Approximate date outside configured window; not a contradiction':
    'Приблизительные даты требуют уточнения.',
  'Disjoint date intervals in the same explicit calendar':
    'Диапазоны дат одного календаря не пересекаются.',
  'Equal date': 'Даты совпадают.',
  'Overlapping partial, approximate or range dates': 'Возможные диапазоны дат пересекаются.',
  'Place exceeds the existing normalizer bound; original retained':
    'Название места слишком длинное для сравнения.',
  'Unspecified place role; no subject location inferred':
    'Не уточнено, к какому событию относится место.',
  'C-03 normalized literal place correspondence': 'Совпало нормализованное написание места.',
  'Different explicit place strings; historical geography unresolved':
    'Названия мест различаются, историческая география требует проверки.',
  'Literal structured context contains requested terms; characteristic role unverified':
    'В тексте присутствуют указанные признаки, их смысл требует проверки.',
  'No requested terms in this field; not a historical contradiction':
    'Запрошенных слов в этом поле нет.',
  'Relative semantics are not extracted; shared surnames do not establish kinship':
    'Родство по общим фамилиям подтвердить нельзя.',
  'Source alternatives retained for researcher review':
    'Источник содержит альтернативные сведения.',
  'No comparable structured value; absence is not a contradiction':
    'Нет сравнимых структурированных сведений.',
};

export function openListReason(description: string) {
  return reasons[description] || 'Основание требует проверки по сведениям карточки.';
}
