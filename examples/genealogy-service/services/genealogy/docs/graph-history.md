# C-04.5: происхождение и контракт истории

## Чтение происхождения

```python
from genealogy_matching.graph import node_provenance, edge_provenance, verify_graph_provenance

node = node_provenance(snapshot, node_key)
edge = edge_provenance(snapshot, edge_key)
report = verify_graph_provenance(snapshot, reader=authorized_reader)
```

NodeProvenance содержит исходные MentionFacts и MatchingDataset, mention IDs,
действительный person_id при существующем подтверждении, альтернативы, факты,
contradicts_ids, literal source quotes и C-01 revision/decision references. Group key
не становится Person ID. Отклонённые C-01 решения доступны и после разделения узлов.

EdgeProvenance содержит каждое исходное GraphRelation, направление, confidence,
origin/status/current, effective_revision_id, references и dependency_chain.
AssertionProvenance выделяет direct / derived / mixed / unspecified и положительные,
отрицательные основания, версии алгоритма/конфигурации. Для reviewed relation эти
поля берутся **из проверенной ревизии**, даже если последняя автоматическая ревизия
содержит другую evidence type, score или основания. Её данные остаются audit basis.
Неизвестная прямота доказательства остаётся unspecified; цитата не выдумывается.

Для sibling из общего подтверждённого родителя цепочка ведёт к реальным parent
relation IDs и их источникам. Циклические ссылки обходятся с visited. Родительские
противоречия и альтернативные факты сохраняются. Внешний ConfirmedKinship обозначен
external_confirmation, не выдается за Backend RelationDecision/RelationRevision.
local-c02 computation также не выдаётся за постоянный ID общей БД.

`from_relation_history(RelationRead, RelationHistory)` требует полный существующий
history packet (при необходимости Backend собирает страницы). Проверяются уникальность,
review action/version, reviewed revision и семантика. В графе остаётся только выборка
необходимых immutable revision/decision records — не копия всей истории C-02.
Из revision получается реальный RelationRun ID, через который читается exact config
и input manifest из существующей БД. C-01 использует прежний from_match_detail.

`reconstruct_graph(datasets, match_details=..., relation_records=((dto, history), ...),
source_revision=...)` строит выбранное согласованное состояние по этим форматам без
новой таблицы. Выбор as-of состояния и доступ к данным выполняет Backend. Добавление
более поздних C-02 решений не меняет материализацию выбранных старых записей.
Восстановление точных исторических байтов/ID требует исходного checkpoint, конфигурации,
доступной версии алгоритма и неизменяемых записей; отсутствие данных явно диагностируется.

## Проверка

ProvenanceReader выполняет авторизованные точные чтения:

- checkpoint() — текущий согласованный source/decision checkpoint той же области;
- source(input_version_id, extraction_version_id) — SourceRecord с точным MatchingDataset
  и независимым current; отсутствие версии возвращает None, а не latest;
- record(StoredReference) — существующая запись указанного system/kind/entity/revision.

Reader должен читать корректный as-of view структурированных исправлений и проверять
StoredFile/ArtifactVersion существующим ResultService. Хэш публичного JSON не считается
checksum оригинального blob. Backend сам проверяет ACL и личность: строка reviewer_id,
локальный checksum/receipt не являются аутентификацией. Для нескольких версий/structured
views одного OCR reader разрешает именно исторический контекст нужного checkpoint,
не подменяет его текущей индексной проекцией.

Без reader проверяется embedded reproducibility/integrity, scope=embedded и current=None.
С reader дополнительно проверяются точные источники, существование revision/decision/run,
action, reviewer и сохранённые fingerprints/payloads, scope=authoritative. valid означает
проверенную целостность/ссылки в указанном scope, не историческую истинность или
статистическую достоверность родства. Для подтверждения воспроизводимости C-02 передайте
analysis_results и точные RelationshipContext: используется существующий infer_relationships.
replay_verified=True означает успешный replay всех переданных результатов; отсутствующий
контекст не объявляется replay. Необязательный replay не заменяет source/decision checks.

Коды диагностики включают INPUT_FINGERPRINT_MISMATCH, SNAPSHOT_FINGERPRINT_MISMATCH,
INPUT_MANIFEST_MISMATCH, PROJECTION_MISMATCH, MISSING_SOURCE, SOURCE_VERSION_MISMATCH,
SOURCE_METADATA_MISMATCH, QUOTE_MISMATCH, MISSING_DEPENDENCY, RECORD_MISMATCH,
RECORD_FINGERPRINT_MISMATCH, ASSERTION_RECORD_MISMATCH, STALE_SOURCE,
STALE_REFERENCE, STALE_CHECKPOINT. Stale не равен corrupt: исторически корректное
подтверждение может быть неактуальным. Missing/error делает valid=False. Для отсутствующей
версии не создаются заменяющие URL/цитаты. Permission errors остаются ошибками доступа.

## Ревизия и сохранение

```python
from genealogy_matching.graph import revision_from_update, request_revision_save

revision = revision_from_update(
    update, source_event, previous=previous_revision, reader=backend, contexts=contexts
)
receipt = request_revision_save(backend, revision)
```

Для первого снимка используется create_graph_revision(snapshot, source_event, reader=...).
GraphChangeEvent задаётся по реальному событию: OCR/extraction/structured correction,
match/relation decision либо reanalysis с ссылками на source records. ID/автор не
генерируются из имени. Смена reviewed статуса/семантики требует точного нового decision
reference соответствующего отношения; неизменяемую reviewed revision нельзя переписать.

GraphRevision — c-04.5 envelope: content-addressed revision_id, previous_revision_id,
исходный GraphSnapshot и его input fingerprint/algorithm/config, event/reason, structural
node/edge diff, removed/added active edges, stale dependencies, source references,
C-02 results и report. Removed active edge означает исключение из актуального
представления, а не физическое удаление источника/подтверждения. Без изменения снимка
возвращается прежняя ревизия. Повтор запроса идемпотентен по полному содержимому.

Модели frozen и проверяются content seal. Вложенные Python dict технически mutable;
их изменение инвалидирует seal при повторном использовании. Передача/хранение —
канонический JSON с обязательной перевалидацией, а не доверие к Model.model_copy.
Тестовый адаптер сохраняет независимые immutable bytes и проверяет отсутствие overwrite.

GraphHistoryBackend — синхронный Protocol: current(), revision(), history(), append(),
checkpoint()/source()/record(). Реальный async Backend может подготовить авторизованный
согласованный read view, использовать публичный SaveGraphRevision DTO и выполнить
собственную async транзакцию сохранения с теми же обязательствами. Ни новый SQL writer,
ни Worker/HTTP endpoint в библиотеке не подключены.

request_revision_save проверяет seal, текущие datasets/identity/review manifests,
source checkpoint и head, затем передаёт SaveGraphRevision. append обязан повторить
проверки **атомарно** с фиксацией записи: source checkpoint и previous head CAS,
append-only content, повтор idempotency_key с теми же байтами. Чек до append не
защищает от гонки без повторной проверки внутри транзакции. history() требует
авторизованной стабильной пагинации по сохранённой цепочке. SaveReceipt возвращается
только после операции и честно сообщает stored/durable/storage_reference.

Тестовый MemoryBackend не имеет дисковой/серверной долговременности: durable=False.
Сохранность GraphRevision после перезапуска сервера здесь не доказана. Источники,
C-01/C-02 revisions/decisions и structured corrections уже сохраняются существующим
Backend. Вариант их переиспользования для graph envelope описан в отдельном proposal;
его применение требует согласования, не внедрено в этом этапе.

## Совместимость старых снимков

Builder теперь сохраняет input_current_flags — исходные current flags до нормализации
source freshness. Это позволяет проверить прежний input_fingerprint и не выдавать
построенное stale значение за входное. Поле не меняет прежнюю формулу snapshot_id.
Старые normal/current C-04.1/2 снимки проверяются без него. Если старая stale проекция
потеряла исходные flags, для доказательства исходного fingerprint нужен настоящий
build manifest; он не восстанавливается выдумыванием и история не переписывается.
