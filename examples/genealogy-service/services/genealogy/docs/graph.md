# C-04: графовая проекция

Публичный модуль `genealogy_matching.graph` строит граф из `GraphInput`.
Зависимости ядра: существующие модели C-01/C-02 и Pydantic. При обычном импорте
родительского `genealogy_matching` нужны зависимости, объявленные его pyproject.toml
(RapidFuzz, pymorphy3). Для адаптеров C-03 дополнительно требуется существующий
пакет `genealogy-search`. FastAPI, PostgreSQL, Redis и Worker графу не требуются.

```python
from genealogy_matching.graph import GraphInput, GraphConfig, build_graph, validate_graph
from genealogy_matching.graph.adapters import from_proposal

# dataset: проверенный MatchingDataset; result: существующий вывод C-02
snapshot = GraphInput(
    datasets=(dataset,),
    relations=tuple(from_proposal(p, revision_id=p.id) for p in result.proposals),
    source_revision="authorized-source-checkpoint-1",
)
graph = build_graph(snapshot, GraphConfig(publication_threshold=35))
active_edges = graph.projection()
audit_edges = graph.projection(audit=True)
weak_edges = graph.projection(include_weak=True)
stale_edges = graph.projection(include_stale=True)
connections = graph.connections(graph.nodes[0].key)
conflicts = validate_graph(graph)
serialized = graph.model_dump_json()
restored = type(graph).model_validate_json(serialized)
```

При наличии настоящего C-02 revision_id передавайте его вместо локального ключа
предложения. Для библиотечного вывода без сохранённой ревизии используйте явно
обозначенный ключ локального вычисления: это не ID Backend revision.

## Граница доверия

GraphDataProvider.snapshot() возвращает согласованный авторизованный GraphInput.
Библиотека не удостоверяет личность исследователя по ID, локальному receipt или
логическому флагу. Провайдер обязан проверить доступ, подлинность и полноту решений,
выбрать эффективные ревизии и перечитать freshness исходных данных в одной
согласованной контрольной точке. Передача недоверенного JSON напрямую в GraphInput
не является проверкой решений. Модели библиотеки не предназначены как публичные
HTTP request schemas.

`from_match_detail(detail, datasets)` адаптирует действительный C-01 detail:
требует полный список decisions, history_offset=0 и согласованный статус. Решение
на старой ревизии не объединяет узлы после новой автоматической ревизии.
Сохраняются IDs и полный исходный detail с reviewer/reason.

`from_relation_read(dto)` читает фактический C-02 RelationRead: проверенная
семантика и источники берутся из reviewed_relationship/reviewed_source_refs,
current — из reviewed_evidence_current. Новая автоматическая версия остаётся
в provenance. Её confidence не приписывается прежней проверенной семантике.
`from_confirmed_kinship(link, dataset)` повторно использует build_context C-02
для валидации внешнего ConfirmedKinship. Ручной confidence отсутствует.
`from_proposal` принимает только предложенные отношения; полный proposal
с evidence_ids, context и input versions сохраняется в доказательствах.

## Идентичности и семейная структура

ФИО, похожесть, поисковая релевантность и linked person_id упоминания не объединяют
узлы. Подтверждённые актуальные C-01 решения образуют транзитивные компоненты.
Если A=B и B=C, но A≠C, вся компонента остаётся отдельными mention-узлами,
с диагностикой IDENTITY_CONFLICT. Несовместимые подтверждённые registry IDs
также блокируют объединение. Ничего не удаляется из исходных решений.

`group:<sha256>` — вычисленный ключ представления, меняется при изменении состава;
это не постоянный Person ID. `person:<id>` возможен только для явного
ConfirmedIdentity C-01 из доверенного источника. Все MentionFacts, варианты,
неизвестные значения, даты, места, исходные источники и версии сохраняются
без выбора одного «правильного» значения.

Родительство направлено parent→child; усыновление выделено отдельно. Spouse и
sibling канонизируются после группировки идентичностей. Семантически одинаковые
рёбра объединяют assertions, сохраняя все relation/revision IDs; разные брачные
события и квалификаторы не схлопываются. Никакие дополнительные родственные
факты, вторые родители или связи ребёнка со всеми супругами не создаются.
Существующий validate_family C-02 диагностирует проекцию после объединений:
самосвязи, циклы, противоположные направления и другие конфликты.

## Проекции и актуальность

По умолчанию включаются current confirmed и proposed с confidence >= настроенного
порога. Confirmed не фильтруется по confidence. Rejected доступен в audit.
include_weak включает слабые proposed, include_stale — неактуальные данные;
это независимые переключатели. GraphSnapshot.edges хранит полную проекцию.

Для каждого источника сравниваются source/document/page/input IDs, SHA текста,
extraction version/checksum, цитата и координаты. Несовпадение сохраняет
отношение как stale с диагностикой, исключая его из активной проекции.
SourceReader/GraphDataProvider отвечает за проверку текущей публикации относительно
Backend; хэш старого артефакта сам по себе не доказывает актуальность.

## C-03 и обновление

`from_search_result` принимает C-03 SearchResult; `from_combined_result` — актуальный
CombinedResult Backend archive-search. Они используют существующие SearchPage и
validate_candidate C-03, не выполняют поиск и не меняют индекс. Все выбранные
структурированные сведения страницы берутся из исходного MatchingDataset.
OCR-only hit сохраняется как доказательство и не порождает узлов человека.
Поисковые отношения CombinedHit не преобразуются в подтверждённые рёбра:
эффективные C-02 отношения передаются отдельно через relations.

SourceReader.get(input_version_id) обязан читать авторитетную точную версию,
проверять актуальность, доступ и structured review, а не возвращать запись индекса.
Несовпадение версии/хэша вызывает ошибку. Устаревшая страница сохраняется stale;
доказательства содержат исходные hit и SearchPage. Частичная выдача помечается
SEARCH_PARTIAL; граф найденной выборки не является полным деревом всего архива.

После изменения документа, extraction, решений или обновления C-03 индекса
заново получите согласованный снимок с новым source_revision и вызовите build_graph.
Это полное детерминированное перестроение; фонового обновления и записи Backend
нет. snapshot_id фиксирует содержимое и конфигурацию, input_fingerprint — входы.
Старая проекция остаётся доступной вызывающему коду для аудита/сравнения.
