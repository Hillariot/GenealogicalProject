# Подготовка выпуска Semantic v3.3.3

## Образы и схема БД

Выпуск содержит исправление восстановления Semantic, новые поля DTO, диагностику API/Worker, соответствующий интерфейс Web и регрессионные тесты. Подготовьте два образа одного выпуска по [инструкции развёртывания](deployment.md).

| Образ | Сервисы | Основание |
|---|---|---|
| `BACKEND_IMAGE` | `api`, `worker`, `dispatcher` | Dockerfile API устанавливает пакет `services/extraction` и код API. Все три сервиса используют общий backend-образ. |
| `WEB_IMAGE` | `web` | Изменились компоненты состояния заданий, OpenAPI и сгенерированные типы. |

PostgreSQL по-прежнему использует схему `0017_semantic_units`. Файлы миграций и SQLAlchemy-модели таблиц совпадают с v3.3.2. Новые поля находятся в существующих JSON-колонках. Для перехода с этой ревизии новая миграция не нужна. До запуска сервисов сравните `alembic heads` нового backend-образа и `alembic current` существующей БД. Оба должны показать `0017_semantic_units`. При расхождении разберите состояние схемы отдельно.

Сохраните действующие профили сборки backend, `OCR_COMPONENTS`, настройки NLP, модель, параметры контекста, GPU-узлы, глобальные бюджеты и привязки томов. PostgreSQL, Redis, OCR/GPU-узлы и edge-прокси не требуют пересборки для этого изменения. Выполните обычный согласованный бэкап БД и обоих файловых томов перед обновлением.

## Однократный допуск дополнительной попытки

Процедура предназначена только для известного задания v3.3.2 с тремя израсходованными попытками, четырьмя сохранёнными окнами и отклонением `[3902, 5183)` с `semantic_relation_id`. Подставьте утверждённый идентификатор задания при выполнении. Идентификаторы production, источники и значения настроек не входят в этот документ.

Единственное разрешаемое изменение при допуске — `processing_jobs.max_attempts` с 3 до 4 для указанного задания. Новый пользовательский повтор затем создаётся штатным `POST /api/v1/jobs/{id}/retry` или кнопкой «Повторить обработку» в интерфейсе исследователя. Штатный сервис добавит попытку №4 и outbox, выставит `retry_epoch=4` в текущем JSON состояния. Предыдущие три попытки и существующий журнал останутся сохранёнными.

### Предварительные условия

1. Выпуск v3.3.3 уже установлен во всех трёх backend-ролях и Web, схема подтверждена. Используйте фактический Compose-проект, файл окружения и новый backend-образ Worker согласно инструкции выше. Сравните конфигурацию с использованной для первоначального анализа. Никаких изменений параметров моделей или бюджета для допуска не требуется.
2. Закройте пользовательские записи в согласованном окне обслуживания и дождитесь завершения активных доставок. Остановите dispatcher и Worker штатно. Проверьте отсутствие незавершённых запросов к моделям. Скрипт дополнительно проверит статус, аренду, outbox, активные задания и журнал билетов в БД. Подготовьте согласованный свежий бэкап. Оставьте ingress закрытым до допуска и постановки нужного повтора.
3. Сохраните Python-блок ниже в защищённый временный административный файл `semantic-grant.py` на узле оператора. Он использует существующие классы служебного приложения, текущие переменные окружения Worker и оригинальную схему БД. Он не выводит текст источника, проекции, отпечатки, токены аренды, адреса или настройки моделей. Ошибки проверки со значениями из хранилища выводятся только по типу исключения.

### Скрипт предварительной проверки и допуска

```python
import asyncio
import sys
from types import SimpleNamespace

from sqlalchemy import select, text

from genealogy_api.config import Settings
from genealogy_api.database import Database
from genealogy_api.models import (
    ArtifactVersion,
    JobOutbox,
    ProcessingJob,
    SemanticAdmission,
    SemanticUnit,
)
from genealogy_api.pipeline import extraction_input
from genealogy_api.repositories.documents import DocumentRepository
from genealogy_api.repositories.queue import QueueRepository
from genealogy_api.services.queue import JobQueueService
from genealogy_api.services.results import ResultService, current_text_version
from genealogy_api.worker import local_storage
from genealogy_extraction.core import ExtractionRequest, ExtractionResult, SemanticWindowState
from genealogy_extraction.semantic_resume import Projection
from genealogy_extraction.semantic_scheduler import Journal


class Stop(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Stop(message)


async def grant(database, settings, job_id, apply):
    pool = settings.qwen.semantic_pool
    require(
        settings.processing_enabled
        and settings.nlp_extraction_enabled
        and settings.nlp_extraction_mode == "semantic"
        and pool,
        "Semantic processing is not enabled",
    )
    require(
        settings.processing_handler
        in ("genealogy_api.pipeline:process", "genealogy_api.pipeline:process_extraction"),
        "Unexpected processing handler",
    )
    queue = JobQueueService(database, local_storage(settings), settings)
    results = ResultService(database, settings, queue)

    async with database.transaction() as session:
        require(session.get_bind().dialect.name == "postgresql", "Expected PostgreSQL")
        await session.execute(text("SET LOCAL lock_timeout = '3s'"))
        repo = QueueRepository(session)
        locked = await repo.lock_job(job_id)  # document, then job, as in the normal queue
        require(locked is not None, "Job not found")
        job, last = locked
        require(
            job.status == "failed"
            and job.kind in ("extraction", "integration")
            and job.ocr_page_id is None
            and not job.rerun_requested,
            "Unexpected job state or scope",
        )
        require(
            job.max_attempts == 3
            and last.attempt_number == 3
            and [a.attempt_number for a in job.attempts] == [1, 2, 3]
            and all(
                a.status == "failed"
                and a.failure_code == "EXTRACTION_PARTIAL"
                and a.finished_at is not None
                for a in job.attempts
            ),
            "Expected exactly three exhausted partial attempts; grant already used or state changed",
        )
        require(
            job.lease_token is None and job.lease_expires_at is None and job.heartbeat_at is None,
            "Job lease is still present",
        )
        require(await repo.active(job.document_id) is None, "Document has an active job")
        require(
            await session.scalar(
                select(ProcessingJob.id).where(ProcessingJob.status == "running").limit(1)
            )
            is None,
            "Another processing job is running; maintenance required",
        )
        outboxes = list(
            await session.scalars(
                select(JobOutbox).where(JobOutbox.attempt_id.in_([a.id for a in job.attempts]))
            )
        )
        require(
            len(outboxes) == 3 and all(o.consumed_at is not None for o in outboxes),
            "Previous delivery is unconsumed or missing",
        )
        admission = await session.get(SemanticAdmission, 1, with_for_update=True)
        require(admission is not None, "Missing Semantic admission record")
        require(
            not any(
                s.get("delivery", {}).get("job") == job_id and (s.get("owner") or s.get("writing"))
                for s in admission.state.get("slots", {}).values()
            ),
            "Previous Semantic delivery still owns a slot; investigate without resetting tickets",
        )

        progress = job.semantic_progress or {}
        require(
            progress.get("phase") == "partial"
            and (
                progress.get("completed"),
                progress.get("total"),
                progress.get("covered"),
                progress.get("chars"),
                progress.get("calls"),
            )
            == (3, 4, 3902, 5183, 6),
            "Saved progress differs from the accepted incident",
        )
        require(
            all(
                type(progress.get(k)) is int and progress[k] >= 0
                for k in ("calls", "tokens", "cycles", "stalls", "splits")
            )
            and progress["tokens"] > 0
            and progress["cycles"] > 0,
            "Missing or invalid persistent budget counters",
        )
        require(
            not progress.get("exhausted_reason")
            and progress["calls"] < pool.max_job_calls
            and progress["tokens"] < pool.max_job_tokens
            and progress["cycles"] < pool.max_cycles
            and progress["stalls"] < pool.max_stalled_cycles
            and progress["splits"] <= pool.max_job_calls,
            "Global Semantic budget exhausted",
        )

        # Reconstruct the exact input the next delivery will use.
        document = await DocumentRepository(session).get(job.document_id)
        require(
            document is not None and len(document.pages) == 1,
            "Expected the original single-page document",
        )
        page = document.pages[0]
        await queue.ready_sources(session, document.id)
        scope = SimpleNamespace(job_id=job_id, document_id=document.id)
        if job.kind == "extraction":
            require(len(job.input_version_ids or []) == 1, "Expected one frozen input")
            source_version = job.input_version_ids[0]
        else:
            require(
                settings.processing_handler == "genealogy_api.pipeline:process",
                "Integration handler differs",
            )
            current = await current_text_version(session, page.id)
            if page.original_file.mime_type.startswith("image/"):
                require(
                    document.kind != "other"
                    and not (
                        settings.ocr_node_compare_document_id == document.id
                        and settings.ocr_node_compare_engines
                    ),
                    "Integration would require additional OCR work",
                )
                prior_ocr = await session.scalar(
                    results._job_versions(scope, page.id, "recognition")
                )
                require(prior_ocr is not None, "Missing previous OCR result")
                _, _, ocr = await results._load(session, prior_ocr, document.id)
                require(ocr["data"]["status"] == "completed", "Previous OCR not complete")
                source_version = (
                    current.id if current and current.artifact_kind == "correction" else prior_ocr
                )
            else:
                require(current is not None, "Saved source text is missing")
                source_version = current.id
        version, _, payload = await results._load(session, source_version, document.id)
        require(version.page_id == page.id, "Source page differs")
        source, fragments, structure = extraction_input(
            payload, page.page_number, include_structure=True
        )
        require(isinstance(source, str) and len(source) == 5183, "Source size differs")
        request = ExtractionRequest(
            document_id=document.id,
            page_id=page.id,
            source_id=document.source_id,
            input_version_id=version.id,
            text=source,
            fragments=fragments,
            structure=structure,
            document_type=document.kind,
            page_number=page.page_number,
        )
        artifact_id = await session.scalar(
            results._job_versions(scope, page.id, "extraction").where(
                ArtifactVersion.parent_version_id == version.id
            )
        )
        require(artifact_id is not None, "Previous partial extraction artifact missing")
        _, _, artifact = await results._load(session, artifact_id, document.id)
        require(
            ExtractionResult.model_validate(artifact["data"]).request == request,
            "Published extraction input differs from actual retry input",
        )

        # Use the same hash implementation as the scheduler, without opening the ledger.
        journal = Journal(SimpleNamespace(store=None, config=pool, settings=settings.qwen), request)
        key = progress.get("key")
        require(
            key in (journal.key, *journal.compatible_keys),
            "Fingerprint incompatible with this request and Worker configuration",
        )
        units = list(
            await session.scalars(select(SemanticUnit).where(SemanticUnit.job_id == job_id))
        )
        require(
            len(units) == 5 and all(u.fingerprint == key for u in units),
            "Expected one unchanged fingerprint and five ledger rows",
        )
        rows = {u.unit: u.payload for u in units}
        plan = sorted(rows["plan"])
        require(
            len(plan) == 4 and plan[-1] == [3902, 5183, "recovery_child"],
            "Unexpected saved partition",
        )
        cursor = 0
        for start, end, flag in plan:
            require(
                start == cursor and start < end and flag == "recovery_child", "Invalid partition"
            )
            cursor = end
            row = rows[str(start)]
            review, people, facts, stats = Projection.validate_python(row["output"])
            require(
                len(review.context) == 1
                and (review.context[0].start, review.context[0].end) == (start, end),
                "Saved review boundaries differ",
            )
            if start == 3902:
                require(
                    row.get("rejected") == [start, end]
                    and review.status == "deferred"
                    and review.semantic_window is None
                    and review.termination_reason == "invalid_output"
                    and not people
                    and not facts
                    and row.get("retry_epoch", 0) < 4,
                    "Expected one retryable rejection",
                )
                require(
                    any(
                        t.get("response_complete")
                        and t.get("http_status") == 200
                        and any(
                            e.get("code") == "semantic_relation_id"
                            for e in t.get("schema_errors", [])
                        )
                        for t in (stats.semantic_attempts or [])
                    ),
                    "Expected relation ID diagnostic",
                )
            else:
                state = SemanticWindowState.model_validate(row["state"])
                stages = stats.semantic_stages or {}
                require(
                    "rejected" not in row
                    and state.phase == "completed"
                    and (state.start, state.end) == (start, end)
                    and review.status == "completed"
                    and review.semantic_window == state
                    and {"identity", "normalization", "grounding", "projection"} <= stages.keys()
                    and stages["projection"]["accepted"] == len(facts),
                    "Completed projection missing or inconsistent",
                )
                grounding = stages["grounding"]
                require(
                    grounding["inputs"]
                    == sum(grounding[k] for k in ("accepted", "rejected", "ambiguous")),
                    "Saved grounding metrics inconsistent",
                )
        require(
            cursor == 5183 and set(rows) == {"plan", *(str(p[0]) for p in plan)},
            "Incomplete ledger",
        )

        if apply:
            job.max_attempts = 4  # Sole mutation; transaction commits on success.
            await session.flush()
            await session.refresh(job, ["max_attempts", "semantic_progress"])
            require(
                job.max_attempts == 4 and job.semantic_progress == progress,
                "Grant verification failed; transaction rolled back",
            )

        return {
            "attempts": 3,
            "max_attempts": 4 if apply else 3,
            "restored_completed": 3,
            "retry_pending": 1,
            "covered": 3902,
            "chars": 5183,
            **{k: progress[k] for k in ("calls", "tokens", "cycles", "stalls", "splits")},
        }


async def main():
    require(len(sys.argv) == 3 and sys.argv[2] in ("check", "grant"), "Use JOB_ID check|grant")
    settings = Settings()
    database = Database.from_settings(settings)
    try:
        summary = await grant(database, settings, sys.argv[1], sys.argv[2] == "grant")
    finally:
        await database.close()
    print("GRANTED" if sys.argv[2] == "grant" else "CHECK OK", summary)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Stop as exc:
        print("ABORT:", str(exc), file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print("ABORT:", type(exc).__name__, file=sys.stderr)
        sys.exit(1)
```

### Выполнение оператором

Используйте функцию `dc` из [инструкции развёртывания](deployment.md), с правильными именем проекта, env и Compose-файлами. Введите точный утверждённый ID через переменную окружения оболочки оператора. Скрипт выполняется из нового образа Worker, с его текущими настройками и подключёнными томами.

```sh
read -r JOB_ID
dc run --rm --no-deps --pull never -T worker python - "$JOB_ID" check < /path/to/semantic-grant.py
```

Режим `check` использует транзакционные блокировки для проверки согласованного снимка без изменения данных. Ожидается `CHECK OK`, `attempts=3`, `max_attempts=3`, `restored_completed=3`, `retry_pending=1`, `covered=3902`, `chars=5183`, `calls=6` и текущие числовые бюджеты. Любой `ABORT` означает остановку процедуры до выяснения причин.

После сверки проверки и подтверждения ещё одной попытки выполните один раз:

```sh
dc run --rm --no-deps --pull never -T worker python - "$JOB_ID" grant < /path/to/semantic-grant.py
```

Ожидается `GRANTED` с теми же значениями, кроме `max_attempts=4`. Проверки повторяются под блокировками при допуске. Повторный запуск `grant` отклоняется условием `max_attempts == 3`, в том числе если попытка №4 уже завершилась. SQL UPDATE счётчиков, `semantic_progress`, `semantic_units`, `semantic_admission`, текстовых версий, попыток и outbox вручную не требуется.

Поднимите обновлённый API и Web по принятой процедуре выпуска. Через штатный API с действующей сессией исследователя и CSRF или через Web выполните **один** явный повтор того же задания. До возобновления Worker/dispatcher проверьте состояние `queued`, `attempt_count=4`, `max_attempts=4`, новый outbox и сохранённое покрытие 3902/5183. Если POST вернул 409 или соединение прервалось, прочитайте состояние задания перед любым повтором; дополнительный допуск уже выдан и увеличивать лимит ещё раз нельзя. При необходимости можно вызвать штатный retry после устранения блокера, только если история ещё содержит три попытки и лимит равен четырём.

Возобновите штатную доставку при согласованном выпуске. Ожидается `restored=4`, `restored_completed=3`, `retry_pending=1` при восстановлении, без повторных генераций для первых трёх окон. При корректном ответе последнего окна ожидаются `completed=4`, `covered=5183`, `retry_pending=0`, одна дополнительная генерация и накопленный `calls=7`, если не возникли транспортные повторы. Точное число токенов резервируется по действующим лимитам; если резерва не хватит, Worker завершит попытку с `SEMANTIC_EXHAUSTED`. При повторном отказе или исчерпании бюджета задание остаётся частичным, журнал сохранён, дальнейшие пользовательские попытки недоступны.

Сам допуск сохраняет журнал и результаты в полном объёме. При полном успешном завершении сервис штатно публикует итоговую неизменяемую версию артефакта и очищает временные `semantic_units` этого задания. Резервная копия до допуска сохраняет исходный журнал для аудита.

## Локальная проверка процедуры

На отдельной PostgreSQL 18 проверены два синтетических задания, `extraction` и `integration`, с тремя израсходованными попытками и журналом старого формата. В обоих случаях предварительная проверка оставила строки БД без изменений. Несовместимый отпечаток, исчерпанный бюджет, другое активное задание и повторный запрос допуска были отклонены. При успешном допуске изменилась только строка задания в поле `max_attempts`. Штатная четвёртая попытка отправила модели только оставшееся окно и достигла покрытия 5183/5183 при семи накопленных генерациях. Сохранены три прежние попытки, исходный отпечаток, содержимое журнала и счётчики до постановки повтора. Тест схемы с Alembic и сопоставлением моделей прошёл на PostgreSQL и SQLite.
