# NLP-01—NLP-03 — сводный отчёт

11.12.2026. Рабочая ветка `devbridge/nlp/reviewer-resolver-optimization`.
NLP-03 продолжен от пользовательского коммита NLP-02
`4acec639eca878a68b697a12d5b63b1311d2f4ea`; код и отчёты NLP-01/02 сохранены.
Новые commit/push/merge, подключения к GPU-серверу и развёртывание не выполнялись.

## Выполнение исходных пунктов

| Этап / требование | Результат |
| --- | --- |
| NLP-01: изучить Hybrid, экспериментальный агент, Reviewer, Resolver, evidence | Изучены существующие QwenExtractor, экспериментальный pipeline, RecordProof, DTO и проекции; самостоятельных production Reviewer/Resolver ранее не было |
| Выборочно направлять сомнительные/пустые фрагменты на проверку | Реализованы сигналы, приоритеты, ограниченный контекст записи/документа, структурированные findings/citations |
| Проверять ФИО, даты, места, события, родство, источник | Reviewer + существующие проверки доказательств, OCR/дореформенной орфографии и приблизительных значений |
| NLP-02: безопасно соединять основной и дополнительный результат | Additive Resolver, альтернативы/источники, proposed status, сохранение исходных результатов и ручных решений |
| Ошибки, недоступность, лимиты, повторные проверки | Общий ограниченный budget попытки задания, circuit stop, bounded retries, TTL/LRU кеш и диагностика |
| Совместимость с зависимостями родственных связей | Сохраняются IDs/depends_on_ids, проверены from_extraction/plan_update и ручное подтверждение |
| NLP-03: изучить runtime и оптимизации, подготовить три профиля | Опциональные env/Compose, офлайн-validator, расчёты и runbook; фактическая установленная модель/сервер не установлены |
| Тесты, отчёты, локальный review | Автотесты и Ruff пройдены; три этапных отчёта и этот сводный отчёт подготовлены |
| Аппаратная производительность и реальное качество Qwen | Требуют отдельного измерения; не выдаются за результат моков |

Разделы 2/3/4 ТЗ учитываются сохранением источников, альтернатив, неизвестных и
ручного решения об идентичности/связях. Совпадение ФИО не объединяет персон. Раздел 9
требует фактической оценки: показатель 75% и качество реальной Qwen не заявляются.

## Reviewer и Resolver

Переиспользованы сегментация, QwenClient, RecordProof/проверка span и цитат,
SourceRef/Uncertain/mentions/facts, project_fact, существующие batch газет,
immutable API artifacts, Worker fencing и пересчёт зависимостей графа.

Reviewer выбирает записи с недостаточной уверенностью, повреждённым OCR, неполным
именем, сомнительной персоной, нехваткой доказательств, хронологическими/родственными
противоречиями и признаками пропуска. Проверяет и релевантные строки, где нет mentions.
В RecordReview/ReviewFinding/ReviewCitation сохраняет подтверждения, сомнения,
предлагаемые исправления, пропущенные сведения и цитаты. Контекст ограничен записью
с нужными заголовками/смежными строками, до 10000 символов; точный tokenizer проверяет
полный prompt + выходной бюджет. Неоднозначные случаи остаются исследователю.

Resolver повторно проверяет каждое принятое предложение по исходному тексту.
Не удаляет доказанные первичные значения из-за молчания Reviewer, не перезаписывает
ручные решения и не подтверждает автоматические факты. Частичный/некорректный ответ
или недоступность сохраняют основной результат. Противоречия остаются альтернативами
с собственными источниками и contradicts_ids. Дедупликация действует по исходному
вхождению/утверждению, а не идентичности ФИО; повторная обработка идемпотентна.
Смена ранее извлечённого полного/частичного имени удерживается для ручного review.

## Сокращение запросов и диагностика

- Первичная обработка страницы предшествует распределению ReviewBudget; приоритетны
  отвергнутые доказательства, конфликты, ошибки ФИО/OCR, затем пропуски/уверенность.
- Один дополнительный проход на выбранную запись, связанные поля проверяются вместе.
  Нет бесконечной рекурсии; физические повторы тоже расходуют общий лимит.
- `QWEN__REVIEW_MAX_CALLS=8`, `REVIEW_RETRIES=0`, `REVIEW_CACHE_ENTRIES=128`,
  `REVIEW_CACHE_TTL_SECONDS=900`. Ключ включает источник, текст/OCR, основной результат,
  настройки модели, prompt/schema и версию алгоритма. Ошибки не кешируются, cache hit
  заново проходит Resolver; конкурентные одинаковые проверки разделяют запрос.
- Бюджет общий для страниц одной job attempt, недоступность закрывает дополнительные
  обращения. Существующий processing_max_attempts ограничивает новые попытки задания.
- Диагностика содержит причины отбора/остановки, счётчики записей, реальных обращений,
  принятых/отклонённых предложений, кеша, доступные usage tokens и HTTP duration.
  Технические логи содержат агрегаты/digest, без полного исторического текста.

Сравнение NLP-01 → NLP-02 на одинаковых **моках двух записей**: первый прогон 4 → 4
запроса, повторный 4 → 2; дополнительные запросы повторно 2 → 0. Два подтверждённых
источником новых факта стали proposed результатами Resolver вместо оставшихся только
предложениями Reviewer. Это проверка поведения кода, не измерение точности Qwen.

## Профили запуска и ресурсы

| Параметр | Economy | Balanced — основной кандидат | Quality |
| --- | --- | --- | --- |
| Context / output | 4096 / 1536 | 8192 / 2048 | 16384 / 4096 |
| Batch / micro-batch | 128 / 32 | 256 / 64 | 512 / 128 |
| Threads / CPU cap | 4 / 4 | 8 / 8 | 8 / 8 |
| GPU layers | 0, CPU | 16, одна выбранная GPU | 99, все доступные слои, одна GPU; опционально layer split двух |
| RAM cap, не замер | 32g | 32g | 48g |
| GPU при условном W=16 GiB | GPU-веса отсутствуют | Грубый план 6.5–8.5 GiB до запаса | Грубый план 19–21 GiB до запаса |
| Условие допуска GPU | Не требуется | Кандидат от 12 GiB свободной VRAM сверх OCR | Кандидат от 24 GiB свободной VRAM сверх OCR либо измеренный split |
| Ожидаемое влияние | Больше CPU latency, экономия VRAM | Частичный offload, умеренный контекст | Больше prefill/output, запас для подробных доказательств |

Это расчётные кандидаты при **допущении** файла 16 GiB и рабочих буферов 2–4 GiB;
не модельный размер с сервера и не гарантия вместимости. Разделение весов 16/64 грубое,
гибридное state/replay требует замеров. Аналитическая full-attention часть KV составляет
0.25/0.5/1 GiB, не всю память. RAM включает host/mmap/buffers, OCR/ОС требуют отдельного
запаса. Значений tok/s и улучшения качества нет. Профили используют одинаковые веса,
f16 KV, non-thinking, schema JSON, parallel 1, checkpoints 0, без авто-fit/prompt cache.

Исходный серверный шаблон — Qwen3-8B Q4_K_M, ориентир b12754, не инвентаризация
Qwen3.8-27B. Установленная версия/квантизация/аппаратные ресурсы неизвестны. Новые
флаги сверены с [официальной версией llama.cpp b12754](https://github.com/ggml-org/llama.cpp/blob/b12754/common/arg.cpp);
актуальная [конфигурация Qwen3.8-27B](https://huggingface.co/Qwen/Qwen3.8-27B/blob/main/config.json)
учтена в расчёте гибридной памяти. Требуется сохранённый help именно установленного
бинарника и smoke конкретного GGUF. Изменять runtime автоматически нельзя.

## Выполненные проверки

Последний прогон NLP-03 повторяет проверки изменённых компонентов NLP-01/02:

| Набор | NLP-03 |
| --- | ---: |
| Extraction, включая Reviewer/Resolver | 209 passed, 95 skipped |
| API Qwen backend/pipeline/structure | 32 passed, 3 skipped |
| DevBridge core + recognition | 418 passed, 4 skipped |
| Новые infra profiles | 20 passed |
| Итого по этим четырём наборам | **679 passed, 102 skipped** |
| Ruff check + format --check | Успешно, 550 Python-файлов |
| Три профиля: dotenv/YAML/render/QwenSettings | Успешно |
| Gold audit-only | 9 cases, 61 reference values, один source_date_missing_month |
| Доверенный stub-demo + workspace check | Успешно |
| git diff --check + новые текстовые файлы | Успешно |

Использованы локальные фикстуры, MockTransport, SQLite/FakeRedis и временные локальные
Git-репозитории, без сети/GPU. Skips относятся к необязательным legacy-зависимостям,
PostgreSQL и реальным OCR assets. Исторический NLP-01: extraction 168/95, Qwen API 31/3;
root/OCR 415/4 и три CLI-теста успешно перепроверены отдельно. NLP-02: 209/95,
32/3 и 418/4 соответственно; его результаты подтверждены текущим прогоном.
Расширенный API прогон NLP-01 выявлял три недоступные проверки из-за отсутствия
pymorphy3; полнота всей API-suite не заявляется. Два текущих API deprecation warnings
не относятся к внесённым изменениям.

Docker CLI и llama-server локально отсутствуют: настоящий compose config, модельные
и аппаратные измерения не выполнены. Подробные команды и пропуски — в этапных отчётах.

## Изменённые и созданные файлы за NLP-01—03

Список относительно корня, включая два пользовательских коммита NLP-01/02 и
локальные результаты NLP-03; `.verification` и `.devbridge` игнорируются Git:

```text
.env.example
NLP-01-report.md
NLP-02-report.md
NLP-03-report.md
NLP-final-report.md
compose.yaml
examples/genealogy-service/apps/api/src/genealogy_api/pipeline.py
examples/genealogy-service/apps/api/tests/test_qwen_backend.py
examples/genealogy-service/infra/.env.example
examples/genealogy-service/infra/compose.qwen.multigpu.example.yaml
examples/genealogy-service/infra/compose.qwen.resources.yaml
examples/genealogy-service/infra/compose.yaml
examples/genealogy-service/infra/qwen-profiles/balanced.env.example
examples/genealogy-service/infra/qwen-profiles/economy.env.example
examples/genealogy-service/infra/qwen-profiles/quality.env.example
examples/genealogy-service/infra/qwen-profiles/site.env.example
examples/genealogy-service/infra/qwen-resources.md
examples/genealogy-service/infra/tests/test_qwen_profiles.py
examples/genealogy-service/infra/verify_qwen_profiles.py
examples/genealogy-service/services/extraction/README.md
examples/genealogy-service/services/extraction/src/genealogy_extraction/core.py
examples/genealogy-service/services/extraction/src/genealogy_extraction/qwen.py
examples/genealogy-service/services/extraction/src/genealogy_extraction/qwen_evidence.py
examples/genealogy-service/services/extraction/src/genealogy_extraction/qwen_extraction.py
examples/genealogy-service/services/extraction/src/genealogy_extraction/resolver.py
examples/genealogy-service/services/extraction/src/genealogy_extraction/review_runtime.py
examples/genealogy-service/services/extraction/src/genealogy_extraction/reviewer.py
examples/genealogy-service/services/extraction/tests/test_qwen.py
examples/genealogy-service/services/extraction/tests/test_qwen_quality.py
examples/genealogy-service/services/extraction/tests/test_resolver.py
examples/genealogy-service/services/extraction/tests/test_reviewer.py
examples/genealogy-service/tasks/NLP-01.json
examples/genealogy-service/tasks/NLP-02-CONFIG.json
examples/genealogy-service/tasks/NLP-02.json
examples/genealogy-service/tasks/NLP-03.json
```

Общие контракты, devbridge.yaml, БД/UI, действующие OCR/серверные конфигурации не менялись.

## Последующее ручное применение

Полная инструкция: [qwen-resources.md](examples/genealogy-service/infra/qwen-resources.md).
Сначала сохранить прежний env/Compose list/command/digest/GGUF SHA, получить реальные
version/help, инвентаризацию CPU/RAM/GPU UUID и пики OCR. Проверить конкретную модель
и шаблон, выбрать профиль/запас памяти, заполнить site env. Офлайн-validator не запускает
runtime; затем оператор выполняет compose config и контролируемый rollout **только NLP**.
Worker получает согласованные клиентские лимиты через прежний nested env, без смены
маршрутов. Выполнить model/schema smoke, один и тот же gold и одновременный OCR/NLP.
При регрессии вернуть сохранённую исходную NLP-конфигурацию, не удаляя данные/тома и
не перезапуская OCR. Все команды этого применения оставлены для оператора.

## Оставшиеся ограничения

- Без аппаратуры неизвестны совместимость конкретной сборки/GGUF, пик гибридного
  состояния/VRAM/RAM, скорость и OCR SLA; профили ещё не допущены к эксплуатации.
- Приоритеты Reviewer внутри страницы; кеш на процесс, budget на job attempt.
  Долговременный общий межпроцессный бюджет не реализован. Смена весов при прежнем
  alias требует явной инвалидации кеша/версии провайдера.
- Автоматическое объединение личностей, публикация Qwen-графа и массовый пересмотр
  прежних immutable artifacts не добавлялись; ручные решения имеют приоритет.
- Контекст Reviewer и сложные неоднозначные имена остаются ограниченными. Thinking,
  Flash Attention, квантованный KV и более агрессивные batch/split требуют отдельного
  сравнительного испытания, а не обещаний повышения качества.
- Независимая разметка, OCR/дореформенная выборка, end-to-end качество и критерии
  раздела 9 ТЗ требуют реальных прогонов. Моки и audit-only этого не заменяют.

На завершении NLP-03 HEAD сохранён, локальные файлы не staged. Ветка
`devbridge/nlp/reviewer-resolver-optimization`; полный `git status --short --branch`
выведен в ответе/журнале выполнения. Пользователь самостоятельно просматривает и коммитит.
