# A-02.3 — Проверка структурированных сведений

Используется существующий FastAPI, авторизация Bearer и журнал `artifact_versions` /
`artifact_payloads`. Согласованные доменные схемы DevBridge не меняются.

## Чтение

`GET /api/v1/documents/{document_id}/structured` сохраняет прежние автоматические
`mentions` и `facts`. Поле страницы `review` добавляет:

- `effective_mentions`, `effective_facts`: проекцию исходного извлечения с ручными правками;
- `base_sha256`: контрольную сумму исходного extraction envelope;
- `revision`: непрозрачную версию страницы, учитывающую extraction, последнюю версию OCR
  и все её структурированные исправления;
- `field_corrections`: происхождение ручного значения по ключу `mention:ID` / `fact:ID`;
- `applied_correction_ids`, `previous_correction_count`, `needs_recalculation`.

`review=null` означает отсутствие извлечения. Существующий `status=stale` сообщает
об изменении OCR. Исходные автоматические сведения возвращаются без перезаписи.

## Исправление одного поля

`POST /api/v1/documents/{document_id}/structured/corrections`, только активный researcher:

```json
{
  "correction_id": "unique-request-id",
  "artifact_version_id": "extraction-version-id",
  "based_on_sha256": "<64 lowercase hex from review.base_sha256>",
  "expected_revision": "<64 lowercase hex from review.revision>",
  "operation": "fact_value",
  "target_id": "fact-id",
  "predicate": null,
  "value": {
    "value": "1861",
    "precision": "approximate",
    "earliest": null,
    "latest": null,
    "original": "около 1861 года"
  },
  "reason": "Проверено по скану"
}
```

Операции: `mention_name` меняет ФИО упоминания; `fact_value` меняет один факт;
`add_fact` добавляет факт/альтернативу существующему упоминанию. Только для
`add_fact` нужен `predicate`: birth_date, birth_place, death_date, death_place,
sex, residence, age или occupation. ФИО остаётся одной исторической строкой:
существующий контракт не определяет безопасного разделения на части.

Точность: exact / approximate / range / unknown. Для unknown значение null, для
range нужны обе границы; строки до 4000 символов. Даты и пол не выводятся из имени.
Неизвестное не подменяется придуманным значением. Лишние поля запроса запрещены.

Сервер проверяет документ, страницу, текущую extraction-версию, SHA и revision,
принадлежность target и source_refs. Источники копируются с исходного сведения:
их идентификаторы, автора и время нельзя прислать/изменить. Ответ 201 содержит
созданную версию, предыдущий вариант, source_refs, автора, время и признак active.

409 требует обновления данных с сохранением черновика; автоматического объединения
или подмены базы нет. Неизменный повтор с тем же correction_id и автором возвращает
тот же результат, в том числе после изменения revision. Другой запрос с этим ID — 409. Запись сериализуется существующей блокировкой строки документа FOR UPDATE
на PostgreSQL; SQLite служит только облегчённой тестовой средой.

## История и хранение

`GET /api/v1/documents/{document_id}/structured/corrections` доступен viewer и
researcher; limit 1–100 (по умолчанию 50), offset >= 0, необязательный page_id.
История содержит автора/время/предыдущий вариант/причину/источники. active означает
принадлежность текущей extraction, а не отсутствие последующих правок того же поля.

Миграция не требуется: используется существующий свободный artifact_kind
`structured_correction`, origin=researcher, parent_version_id=extraction,
author_id и неизменяемые JSON-файлы/зеркала PostgreSQL. Уже существующие триггеры
запрещают UPDATE/DELETE artifact_versions и artifact_payloads. Исходный OCR,
изображение и extraction не записываются обратно; новые поля/таблицы не создаются.
История читается из Backend, браузер хранит только текущий несохранённый черновик.

После новой extraction прежние правки остаются в истории, но не применяются
автоматически к новым идентификаторам. Исследователь сверяет их с новым текстом.

## Зависимые предположения

После ручной правки `needs_recalculation=true`. Существующая проверка актуальности
matching помечает записи этой страницы неактуальными и запрещает подтверждение
старых предположений. Алгоритмы ранжирования/сопоставления не меняются, пересчёта
родства нет. Пока matching не принимает ручную проекцию, этот флаг консервативно
сохраняется и после нового автоматического извлечения. `/reprocess` повторяет
существующее извлечение из выбранного OCR, не переносит ручные правки фактов.

## Проверка

`python -m pytest tests/test_structured.py` из apps/api. Для настоящего PostgreSQL
задайте GENEALOGY_TEST_POSTGRES_URL согласно [database.md](database.md).
Проверяются запись/чтение/идемпотентность/принадлежность/источники, обе роли,
валидация неизвестных значений, неизменяемость первоначальных результатов,
неактуальность matching и две конкурирующие транзакции (201/409). На SQLite
конкурентная блокировка PostgreSQL намеренно пропускается.
