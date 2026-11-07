> B-01+B-02: runtime вынесен в устанавливаемый `genealogy-ocr`.
> Сначала из корня установите `python -m pip install ./examples/genealogy-service/services/recognition`.
> Старые импорты adapters/recognition_interface сохранены как compatibility facade.
> Исторические описания ниже относятся к исходному эксперименту; текущий runtime не импортирует DevBridge или tests.

# Минимальный интеграционный интерфейс распознавания

**Предложение 0.1-experimental**, не production API и не утверждённый общий контракт. [Основание выбора и ограничения](../../docs/ocr/recognition_decision.md). Подтверждённой основной/резервной модели пока нет. pilot_catalog.json задаёт только предварительную техническую пару, не рейтинг качества; модель обязательна в каждом запросе, резерв по умолчанию выключен.

## Использование

Работать из корня checkout с установленным DevBridge. Оболочка требует только имеющиеся зависимости проекта; реальные OCR runtime/локальные веса готовятся отдельно по [adapter guide](../ocr_adapters/README.md). Импорт не загружает движки и не требует FastAPI/Torch/Paddle/OpenCV/JiWER. **Пример ниже запускает реальный адаптер только при прямом вызове recognize; он не выполнялся с реальными моделями в этой задаче.**

```python
import json
from pathlib import Path
from experiments.recognition_interface.contracts import Profile, RecognitionRequest
from experiments.recognition_interface.service import RecognitionService, processing_job_view
from experiments.recognition_interface.storage import LocalRecognitionStore

catalog_data = json.loads(
    Path("experiments/recognition_interface/pilot_catalog.json").read_text(encoding="utf-8")
)
catalog = {name: Profile.model_validate(value) for name, value in catalog_data.items()}
service = RecognitionService(
    benchmark_root=Path("tests/ocr_benchmark"),
    weights_root=Path("experiments/ocr_adapters/weights"),
    catalog=catalog,
)
request = RecognitionRequest(
    processing_id="processing-001",
    sample_path="samples/newspaper/REGISTERED_IMAGE_ID.json",
    source_ids={"source_id": "source-1", "document_id": "document-1", "page_id": "page-1"},
    model="print-cpu-pilot",
    fallback_model="print-reserve-pilot",
    allow_fallback=False,
)
# REGISTERED_IMAGE_ID must be an existing canonical raster Sample; no auto-registration.
outcome = service.recognize(request)
store = LocalRecognitionStore(Path(".verification/recognition-outcomes"))
store.save(outcome)  # new processing directory; never overwrites an existing one
job_view = processing_job_view(outcome)  # plain dictionary; no DB/API write
selected = next(a for a in outcome.attempts if a.attempt_id == outcome.selected_attempt_id)
print(selected.result.recognized_text)  # original model output, including historical spelling
```

`source_ids` должны быть разрешены доверенным будущим контроллером. Совпадение document_id проверяется, если оно есть в Sample; без БД оболочка не доказывает принадлежность источников. Ссылка на исходник — `outcome.source.image.path` относительно benchmark_root, SHA и `outcome.source.source.uri` при наличии. URI не открывается по сети. Результат привязан к входному растру; подготовленные изображения регистрируются отдельно, перенос геометрии к иной странице не делается.

Переключить модель вручную можно полем model и новым processing_id. Чтобы разрешить один резервный запуск, явно задать allow_fallback=True и второй alias. Каталог — доверенная конфигурация сервера: пользователь будущего HTTP API не передаёт executable, weights или произвольный EngineConfig. GPU возможен только в явно настроенном профиле; скрытого GPU/CPU fallback нет. Новые профили могут использовать любой уже реализованный адаптер, но это не подтверждение их пригодности к конкретным документам.

Для повторяемости установить expected_model_version в профиле (`sha256:` инвентаря weights). Null означает незакреплённый пилот. При несовпадении исходный Result остаётся неизменным, attempt.acceptance_error=MODEL_VERSION_MISMATCH, outcome.status=failed; автоматического резерва нет. Фактические model_id, model_version, engine_version, device и параметры находятся в attempts[].result и profile_configuration.

## Политика переключения

| Событие | Результат |
|---|---|
| success, даже пустой текст или низкий confidence | Без резерва; completed, качество NOT_ASSESSED |
| failed, все error.code входят в явный allowlist технических сбоев | Один резерв, только если он явно разрешён; оба Result сохраняются |
| partial / generation limit / неполная геометрия | Без автоматического резерва; partial, отдельное решение оператора |
| Ошибка входа/контракта, неверный model pin, неизвестный код | Без автоматического резерва; ошибка остаётся явной |
| Резерв тоже неуспешен | Обе попытки сохраняются, циклических retry нет |

Allowlist: timeout, CalledProcessError, RuntimeError, FileNotFoundError, ModuleNotFoundError, ImportError, OSError. Смешанные ошибки переключения не вызывают. Это консервативная классификация формального сигнала адаптера; анализ первопричины остаётся в errors/diagnostics. Статус NOT_ASSESSED не меняется по наличию confidence, длине текста или успешному HTTP/процессному завершению.

Ошибки предварительной проверки sample/checksum/неизвестного профиля выбрасываются до запуска модели; будущий контроллер должен превратить их в свои ошибки запроса. Неожиданные исключения executor сохраняются как canonical failed Result; неизвестные типы не дают автоматического резерва. Нарушение image identity/geometry/engine/device отвергается как adapter_contract_violation. Весовые модели, training и сетевые загрузки этот модуль не реализует.

## Форматы и существующие контракты

- [Request schema](schemas/request.schema.json), [пример запроса](request.example.json).
- [Outcome schema](schemas/outcome.schema.json): processing_id, source IDs/image/hash/URI, profile configuration, ordered attempts, выбранный attempt, исходный **Result v1.0 задачи 02**, отдельные статусы исполнения и качества.
- [Correction schema](schemas/correction.schema.json): отдельная правка конкретной попытки.

JSON Schema генерируются Pydantic и проверяются тестом на совпадение с моделями. Межполевые хеши, принадлежность источнику и правила fallback дополнительно проверяет Pydantic; одной JSON Schema для этих инвариантов недостаточно. Отсутствующие native boxes остаются regions=[], отсутствующий confidence не выдумывается. У VLM строгий prompt/raw_response остаются в configuration существующего Result.

processing_id/attempt_id/correction_id используют безопасный Identifier DevBridge; source/document/page IDs совместимы с паттерном существующих схем сервиса. `processing_job_view` соответствует ProcessingJob 1.0.0: kind=recognition, input_ids содержит страницу, result_ids — обе попытки. У текущего контракта нет partial: такая проекция даёт failed с PARTIAL_RESULT_REQUIRES_REVIEW, сохраняя настоящий partial внутри Outcome. Автоматической записи в DocumentPage.original_text нет.

Будущий FastAPI endpoint принимает Request, возвращает processing_id и поручает вызов синхронного recognize отдельному worker. Синхронный inference не следует выполнять в event loop. Здесь **нет роутов, очереди, сервера, БД, миграций, автоматического enqueue или замены production contract**. Перенос в src сервиса, job lifecycle, идемпотентность повторной доставки и согласование контрактов — отдельная задача. Этот prototype работает из checkout и намеренно не добавлен в устанавливаемое ядро DevBridge.

## Ручное исправление

```python
from datetime import datetime, timezone
from experiments.recognition_interface.contracts import TextCorrection

correction = TextCorrection(
    processing_id=outcome.processing_id,
    correction_id="correction-001",  # new ID for each saved correction
    attempt_id=selected.attempt_id,
    based_on_result_sha256=selected.result_sha256,
    corrected_text="Текст, исправленный человеком без изменения исходного OCR",
    editor_id="researcher-1",
    corrected_at=datetime.now(timezone.utc),
)
store.add_correction(correction)
```

Store создаёт `PROCESSING_ID/outcome.json` и новые `PROCESSING_ID/corrections/CORRECTION_ID/correction.json` через атомарный LocalStorage. Существующие processing/correction директории отклоняются. Хеш правки должен совпадать с точным Result выбранной ею попытки; можно исправлять любую сохранённую попытку, не заменяя исходный текст и не меняя выбранный result. `.load()` возвращает отдельный объект, изменение которого не перезаписывает файл. Это неизменяемость через интерфейс хранения, не файловая система с контролем доступа. Editor ID — запись об авторе, не механизм аутентификации; утверждение эталонов/review отдельно.

## Тесты

```text
python -m pytest tests/unit/test_recognition_interface.py
```

Только mock/stub и маленький синтетический PNG: ручной выбор, fallback on/off, timeout, отказ обеих моделей, неизвестные/входные ошибки, пустой/низкоуверенный success, partial, model pin, геометрия/identity, JSON Schema, совместимость ProcessingJob, отдельные исправления и отказ перезаписи. Эти проверки не являются нейросетевым inference или измерением CER/WER настоящих моделей.
