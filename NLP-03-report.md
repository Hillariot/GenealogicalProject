# NLP-03 — опциональные профили ресурсов Qwen / llama.cpp

11.12.2026. Ветка `devbridge/nlp/reviewer-resolver-optimization` сохранена, исходный
HEAD этапа `4acec639eca878a68b697a12d5b63b1311d2f4ea` (пользовательский NLP-02).
Изучены NLP-01/02, их отчёты, QwenSettings/Client, Reviewer/Resolver, API pipeline,
Compose/env, EXT-09 и документация GPU OCR. Изменения NLP-01/02 сохранены.

## Результат и исходные ограничения

Подготовлены три **опциональных кандидата** и офлайн-проверка. Автоматического
применения нет. Существующие compose.qwen.yaml, compose.qwen.pascal.yaml, OCR,
backend defaults и API/UI не изменялись. Сервер не опрашивался; commit, push, merge,
запуск/перезапуск служб, установка и развёртывание не выполнялись.

Репозиторный шаблон относится к **Qwen3-8B Q4_K_M**, контекст 4096, max output 1536,
parallel 1, GPU layers 0, RAM cap 12g / 4 CPU; ориентир EXT-09 — llama.cpp b12754.
Не установлены: фактическая серверная версия llama.cpp/CUDA, digest образа,
Qwen3.8-27B GGUF/квантизация/размер/SHA256, серверные CPU/RAM/GPU/VRAM, пики OCR.
Исторические P104-100 и локальная Windows GPU не приняты за серверную инвентаризацию.
Документация Gateway назначает manuscript/crnn/kansallis GPU0/1/2; актуальные UUID
и наличие свободной карты неизвестны.

Проверены актуальные официальные [llama.cpp](https://github.com/ggml-org/llama.cpp),
[Qwen3.8-27B](https://huggingface.co/Qwen/Qwen3.8-27B) и
[Qwen3.8](https://github.com/QwenLM/Qwen3.8). Параметры привязаны к
[server README b12754](https://github.com/ggml-org/llama.cpp/blob/b12754/tools/server/README.md),
а не к предполагаемой установленной версии. Модель гибридная: 48 linear и 16 full
attention слоёв; обычная формула полного Transformer KV не описывает всю память.
[Конфигурация модели](https://huggingface.co/Qwen/Qwen3.8-27B/blob/main/config.json).

## Профили и новые параметры

| Параметр | Economy | Balanced — основной кандидат | Quality |
| --- | ---: | ---: | ---: |
| Context / output tokens | 4096 / 1536 | 8192 / 2048 | 16384 / 4096 |
| Batch / micro-batch | 128 / 32 | 256 / 64 | 512 / 128 |
| Threads / batch threads | 4 / 4 | 8 / 8 | 8 / 8 |
| GPU layers / device | 0 / none | 16 / CUDA0 | 99 / CUDA0 |
| CPU cap / RAM cap | 4 / 32g | 8 / 32g | 8 / 48g |
| Дополнительные попытки / parallel | 8 / 1 | 8 / 1 | 8 / 1 |

Новые шаблонные переменные: `QWEN_BATCH_SIZE`, `QWEN_UBATCH_SIZE`, `QWEN_THREADS`,
`QWEN_THREADS_BATCH`, `QWEN_DEVICES`, `QWEN_SPLIT_MODE`, `QWEN_TENSOR_SPLIT`;
два UUID `QWEN_GPU_ID_1/2` только для альтернативного multi-GPU overlay.
Переиспользованы существующие QWEN__*, QWEN_GPU_LAYERS, RAM_LIMIT/CPUS,
RUNTIME_IMAGE/MODELS_DIR/GGUF и одно-GPU overlay. Новых runtime-зависимостей нет:
проверка использует существующие QwenSettings, python-dotenv, PyYAML, pytest.

Все профили сохраняют один проверенный GGUF, f16 KV, non-thinking, schema JSON,
строгие доказательства, лимит Reviewer и кеш NLP-02. Economy сохраняет прежний
context/output. Менять reasoning effort без изменения текущего `enable_thinking=false`
бессмысленно; thinking и KV-квантизация оставлены для отдельной оценки качества.
Flash Attention off сохранён ввиду неизвестного backend; context checkpoints 0,
нет prompt/RAM cache, auto-fit или автоматического выбора GPU.

Офлайн-проверка читает env и command override, сверяет бюджет с существующей моделью
настроек, thread/CPU и batch ограничения, pinned digest, basename GGUF, явные UUID,
безопасный none/layer split и имена флагов в **сохранённом** help установленного runtime.
Она не обращается к Docker/endpoint и не доказывает аппаратную совместимость.

## Расчёт ресурсов и эксплуатация

Полная методика, назначения параметров, команды проверки, ручного применения и
возврата: [infra/qwen-resources.md](examples/genealogy-service/infra/qwen-resources.md).
Там отдельно описаны очереди Worker, суммарные job deadlines, измерения cold/warm/cache,
контроль OCR и защита текстов документов в диагностике.

Иллюстрация **при условном GGUF 16 GiB**, не фактические замеры: full-attention часть
KV для трёх профилей 0.25/0.5/1 GiB; отдельное одиночное SSM-состояние около 144 MiB,
без копий и compute buffers. Для Balanced грубая доля весов 16/64 плюс условные
2–4 GiB buffers/state даёт ориентир 6.5–8.5 GiB VRAM до запаса; кандидат от 12 GiB
свободной VRAM после OCR. Quality — ориентир 19–21 GiB до запаса, кандидат от 24 GiB
свободной VRAM или измеренный layer split. Economy не размещает веса в GPU.
RAM caps 32/32/48 GiB — начальные плановые ограничения, не прогноз RSS и не полный
бюджет сервера. Для другого файла оценки пересчитываются. На 8 GiB Balanced не обещан.

Это допущения, не измерения. Реальные веса слоёв, state/replay, mmap, backend и
временные буферы требуют инвентаризации и пикового замера. Значений tok/s и выигрыша
качества нет. Dedicated GPU по UUID предпочтительна; Docker reservation не гарантирует
VRAM. Без измеренного запаса для OCR GPU-профиль не применяется. Возврат адресный,
только NLP, по сохранённому исходному env/command/digest; OCR не останавливается.

## Проверки

Использовано существующее восстановленное локальное Python 3.12 окружение
`.verification/nlp01-env` и bootstrap `.verification/nlp01-run.py` (оба игнорируются Git).
Все тесты без GPU/сети, с существующими фикстурами, SQLite/FakeRedis/MockTransport.

| Проверка | Результат NLP-03 |
| --- | --- |
| Новые infra/tests/test_qwen_profiles.py | **20 passed** |
| Extraction, включая Reviewer/Resolver NLP-01/02 | **209 passed, 95 skipped** |
| Qwen API/Worker, три существующих test_qwen_*.py | **32 passed, 3 skipped** |
| Ядро DevBridge + recognition tests | **418 passed, 4 skipped** |
| python -m ruff check . | Успешно |
| python -m ruff format --check . | Успешно, 550 Python-файлов |
| Три env-профиля через QwenSettings, YAML parse/render | Успешно |
| benchmark --audit-only на kozlovka-gold.json | 9 cases / 61 verified reference values; source_date_missing_month в одном источнике |
| Доверенный stub-demo, workspace check NLP-03 | Успешно |
| git diff --check и проверка новых текстовых файлов | Успешно |

Skips: необязательные Natasha/pymorphy3, PostgreSQL и реальные OCR assets. Два API
предупреждения deprecation относятся к существующим зависимостям/совместимости.
Аудит gold проверяет структуру эталона и источник, не качество модели.
Локальные Docker CLI и llama-server отсутствуют: `docker compose config`, настоящий
help/version/load, OCR/NLP smoke и VRAM/скорость не выполнялись. Подготовлены ручные
команды. Моки не представлены как аппаратная или модельная оценка.

## Созданные файлы

- `examples/genealogy-service/infra/compose.qwen.resources.yaml`
- `examples/genealogy-service/infra/compose.qwen.multigpu.example.yaml`
- `examples/genealogy-service/infra/qwen-profiles/economy.env.example`
- `examples/genealogy-service/infra/qwen-profiles/balanced.env.example`
- `examples/genealogy-service/infra/qwen-profiles/quality.env.example`
- `examples/genealogy-service/infra/qwen-profiles/site.env.example`
- `examples/genealogy-service/infra/verify_qwen_profiles.py`
- `examples/genealogy-service/infra/tests/test_qwen_profiles.py`
- `examples/genealogy-service/infra/qwen-resources.md`
- `examples/genealogy-service/tasks/NLP-03.json`
- `NLP-03-report.md`
- `NLP-final-report.md`

Следующий этап: получить фактическую инвентаризацию и help, подтвердить поддержку
конкретного GGUF/chat template, измерить OCR/NLP одновременно и проверить качество на
независимом эталоне. Порог качества из раздела 9 ТЗ не заявляется достигнутым.
