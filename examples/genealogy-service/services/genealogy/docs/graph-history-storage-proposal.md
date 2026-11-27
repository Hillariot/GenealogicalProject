# Предложение интеграции GraphRevision — не утверждено, не применено

## Что уже есть

C-01: match_proposals/revisions/decisions, prepared matching_records со ссылками на
immutable extraction/text artifacts. C-02: relation_proposals/revisions/evidence/decisions,
relation_runs с exact input manifest, fingerprint, config_version и result/config.
ArtifactVersion/ArtifactPayload/StoredFile сохраняют blob и checksum, source/document/page
IDs; structured_correction — уже существующий append-only kind. Это остаётся authority.

У ArtifactVersion kind ограничен непустым значением, поэтому SQL не запрещает новый
kind. ResultService._record — реальный общий механизм версии/blob и идемпотентности.
Но это **не доказывает готовую интеграцию** graph_revision: запись привязана к одному
Document и требует реального processing attempt либо author+parent; отсутствует
согласованный multi-document graph ownership/ACL и graph-head/source-checkpoint CAS.
Нового типа GraphRevision и writer в текущем Backend нет.

## Вариант A: сначала оценить повторное использование, без DDL

Предлагается согласовать envelope stage/kind graph_revision с data=GraphRevision,
page_id=None и явно выбранным владельцем/scope document. Не выбирать владельца
автоматически и не присваивать фиктивный attempt/author. previous graph revision
связывается с реальным parent ArtifactVersion через утверждённое отображение IDs.
GraphRevision revision_id остаётся content ID проекции, receipt возвращает настоящий
storage reference; источники/decisions не копируются в новые authority-таблицы.

Backend adapter должен в одной транзакции:

1. Проверить доступ ко **всем** документам/источникам графа и реального principal.
2. Заблокировать source scope и head в согласованном порядке существующих locks.
3. Перечитать source/decision checkpoint и previous graph head, выполнить оба CAS.
4. Сохранить новый append-only blob/ArtifactVersion штатной инфраструктурой;
   одинаковый revision_id/idempotency key возвращает те же байты, иной контент отвергается.
5. Фиксировать receipt только после commit, проверить читаемость после нового процесса.

Нужны согласованные payload schema, retention/deletion правила source evidence,
историческое чтение, ACL наследование multi-document scope и pagination/head policy.
Существующие C-01/C-02 записи не удаляются и не меняются. Для старого graph state
reader выбирает stored record versions/as-of checkpoint, не latest из индекса.

## Вариант B: только если A недостаточен

Если head/scope/CAS нельзя корректно выразить существующими ArtifactVersion и locks,
предложить небольшой graph scope/head index, ссылающийся на immutable artifacts.
Потенциальные поля для обсуждения: scope ID/owner, head artifact ID, checkpoint,
optimistic version и список source dependencies. Полное C-01/C-02 содержимое/историю
не дублировать. Конкретная схема, миграция, ограничения и способы авторизации
требуют совместного A/B/C review для точных SHA/checksum; DDL здесь не создан.

## Условия до production writer

- Согласование A (storage/API/jobs/ACL) и C (graph provenance/versions), B (source versions).
- Определить graph scope и что означает изменение/удаление одного source document.
- Contract tests: concurrent append, source correction race, immutable replay,
  отказ доступа, crash/rollback и restart persistence на настоящем хранилище.
- Определить retention данных/истории, schema/version migrations и восстановления
  старого алгоритма/manifest. Локальный receipt/checksum не заменяет GitHub review.

В этом этапе реализованы Protocol/DTO, request coordinator, reconstruct/provenance
алгоритмы и тестовый append-only adapter. Ни A, ни B не внедрены. Тест memory durable=false
не является доказательством долговременного хранения. Предложение не разрешает
автоматическую запись нового kind через private ResultService._record.
