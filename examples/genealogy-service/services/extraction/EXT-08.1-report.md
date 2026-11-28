# EXT-08.1 Эксперимент с GLiNER2.5

Рабочая ветка `devbridge/B/EXT-08.1` создана от `78c8ae73c308d43d682abe7563cd9b289de1ca06`. Этот SHA совпадал с GitHub `main` на момент старта. Идентификатор в DevBridge — `EXT-08-1`, поскольку его формат допускает дефисы.

## Реализация

- Адаптер реализует интерфейс `Extractor` и возвращает экспериментальный подтип `ExtractionResult` для существующего `ExtractionRequest`. Поля эксперимента принадлежат отдельному типу ответа NLP-сервиса. Используются `PersonMention`, `FactAssertion`, `Uncertain`, `SourceRef`, `Span`, идентификаторы упоминаний, выравнивание OCR-фрагментов и разбор дат из `FactExtractor`.
- Схема GLiNER2.5 запрашивает полные имена и отдельные компоненты, даты рождения, брака и смерти, участников, крёстных, свидетелей и поручителей. Направленные предложения о родстве и участии ссылаются на оба упоминания. Привязанные к человеку места идут в факты. Явные географические названия и архивные шифры могут иметь собственный `TextEvidence`, когда у них нет субъекта-персоны.
- Оценка модели сохраняется как некалиброванный confidence. Факт содержит цитату, абсолютные позиции в исходном тексте, ссылку на его версию и зависимости от упоминаний. Неоднозначные даты сохраняют исходное написание и доступную точность. Даты по возрасту, повторное отождествление персон и отношения между раздельными окнами не выводятся.
- Один вызов GLiNER2.5 получает один фрагмент. По умолчанию размер окна 800 символов с перекрытием до 160 символов. Границы по возможности проходят по пробелам. Одинаковые предложения из перекрытия объединяются по позициям. Отдельный HTTP-сервис принимает `ExtractionRequest` по `POST /extract` и отдаёт предложения без записи в хранилище. `GET /health` подтверждает загрузку провайдера. Действующий рабочий процесс API использует существующий Natasha.

## Версии окружения

| Компонент | Версия |
| --- | --- |
| Python в Docker | 3.12.12 |
| Модель | `fastino/gliner2.5-multi-v1`, ревизия `7b005274e82da37dcf1f5fd9d6a2ef413c6a004c` |
| `gliner2[local]` | 2.2.0, `AutoExtractor` с boundary-чекпойнтом |
| PyTorch | 2.12.0, отдельные сборки `+cpu` и `+cu126` |
| Transformers, PEFT | 4.57.6, 0.18.1 |
| Hugging Face Hub, safetensors | 0.36.0, 0.7.0 |
| Natasha, Yargy, pymorphy3, dateparser | 1.6.0, 0.16.0, 2.0.6, 1.5.1 |

Полные версии разрешённых транзитивных зависимостей можно сохранить командой `python -m pip freeze`. Версии в таблице описывают конфигурацию воспроизведения. Модель запускается локально в FP32. Варианты ускорения и компиляция графа отключены. [Карточка модели](https://huggingface.co/fastino/gliner2.5-multi-v1) · [Релиз GLiNER2 2.2.0](https://github.com/fastino-ai/GLiNER2/releases/tag/v2.2.0) · [Колёса PyTorch cu126](https://download.pytorch.org/whl/cu126/torch/)

## Контрольная выборка и результат

[Ручная разметка](experiment/kozlovka-gold.json) содержит девять фрагментов из `Rabochaya_tablitsa_Kozlovka.docx`, 22 упоминания и 39 фактов или текстовых свидетельств. В ней указаны SHA-256 документа и номера абзацев Word, включая ячейки таблиц. В каждом опыте оба провайдера получают одни и те же исходные фрагменты и тип документа. Оценка учитывает точные позиции упоминаний, участников отношений, значения фактов, их точность и самостоятельные текстовые свидетельства. Оцениваются только типы, вручную проверенные в конкретном фрагменте. Например, отдельная строка свидетелей размечена по ролям присутствующих.

| Измерение | Natasha CPU | GLiNER2.5 CPU | GLiNER2.5 P104-100 |
| --- | --- | --- | --- |
| Precision, recall, F1 по типам | Не измерено | Не измерено | Не измерено |
| Загрузка, прогрев, медиана и p95 | Не измерено | Не измерено | Не измерено |
| Пик RAM процесса | Не измерено | Не измерено | Не измерено |
| Пик VRAM PyTorch | — | — | Не измерено |

Локальное окружение не содержит пакетов полного NLP-пайплайна или весов GLiNER2.5. Установка Natasha 1.6.0 из доступного индекса не удалась. Docker и NVIDIA CUDA здесь недоступны. Фактическую полноту распознавания предусмотренных схемой типов предстоит измерить. Контрольная выборка мала и чувствительна к границам имён, исторической орфографии, неполным датам и порядку колонок.

Текст всех девяти фрагментов посимвольно сверен с исходными абзацами DOCX. Пройдено 22 проверки адаптера и базовых правил с имитацией модели и подстановками для недоступных импортов. Проверены смещения, ссылки на источник, повтор на CPU после имитированной ошибки, пропуск отрицания и оценки по ручному эталону. Полный `pytest` остановился на импорте зависимостей и не подтвердил интеграцию с реальными моделями.

## Воспроизведение

Команды ниже выполняются из `examples/genealogy-service` на отдельной машине подготовки. При сборке требуется доступ к PyPI и индексу PyTorch.

```sh
docker build -f services/extraction/experiment/Dockerfile -t istoki-nlp:cpu .
docker build -f services/extraction/experiment/Dockerfile --build-arg TORCH_FLAVOR=cu126 -t istoki-nlp:cu126 .
```

Подготовьте локальный каталог модели. Загрузка нужна один раз на машине с доступом к Hugging Face. Получившийся каталог передаётся на тестовую машину с доступом на чтение для UID 10001.

```sh
python -m venv /tmp/istoki-model-tools
/tmp/istoki-model-tools/bin/python -m pip install 'huggingface-hub==0.36.0'
/tmp/istoki-model-tools/bin/hf download fastino/gliner2.5-multi-v1 \
  config.json encoder_config/config.json model.safetensors tokenizer.json tokenizer_config.json \
  --revision 7b005274e82da37dcf1f5fd9d6a2ef413c6a004c \
  --local-dir "$PWD/istoki-gliner-model"
```

Запускайте провайдеры в отдельных процессах. Скрипт печатает TP, FP, FN, precision, recall и F1 по типам, ошибки по фрагментам, время загрузки, прогрева и обработки, скорость, пик RAM и, для CUDA, пики выделенной и зарезервированной памяти PyTorch. RAM измеряется для процесса целиком. Измерение VRAM охватывает аллокации PyTorch в данном процессе.

```sh
docker run --rm --network none istoki-nlp:cpu \
  python -m genealogy_extraction.benchmark --provider natasha --gold kozlovka-gold.json > natasha-cpu.json

docker run --rm --network none \
  --mount type=bind,src="$PWD/istoki-gliner-model",dst=/model,readonly \
  -e ISTOKI_GLINER_CHECKPOINT_DIR=/model \
  istoki-nlp:cpu python -m genealogy_extraction.benchmark \
  --provider gliner25 --gold kozlovka-gold.json > gliner-cpu.json
```

Для локального HTTP-запуска можно выбрать тот же образ и передать `ISTOKI_NLP_PROVIDER=gliner25`. При отсутствии переменной используется `natasha`. Переменные `ISTOKI_GLINER_DEVICE` (`cpu`, `auto`, `cuda`, `cuda:N`), `ISTOKI_GLINER_CPU_FALLBACK`, `ISTOKI_GLINER_CHUNK_CHARS`, `ISTOKI_GLINER_OVERLAP_CHARS` и `ISTOKI_GLINER_THRESHOLD` читаются при старте. Сервис принимает JSON с текстом готового раздела, а DOCX разбирается на стороне вызывающего приложения. Один процесс обслуживает один запрос извлечения за раз. Повторный одновременный запрос получает 429 в приложении. Заданы ограничения в 1 МиБ на HTTP-тело и 100 000 символов на текстовый раздел.

```sh
docker run --rm -p 127.0.0.1:8080:8080 \
  --mount type=bind,src="$PWD/istoki-gliner-model",dst=/model,readonly \
  -e ISTOKI_NLP_PROVIDER=gliner25 -e ISTOKI_GLINER_CHECKPOINT_DIR=/model istoki-nlp:cpu
```

Проверка запроса из второго терминала

```sh
curl -sS -H 'Content-Type: application/json' http://127.0.0.1:8080/extract \
  --data '{"document_id":"kozlovka","page_id":"birth-165","source_id":"kozlovka","input_version_id":"example-v1","text":"28 июня 1879 г. родилась Ольга "}'
```

## Проверка Pascal и GPU OCR

P104-100 с Compute Capability 6.1 — кандидат для сборки `cu126`. PyTorch указывает CUDA 12.6 для Pascal. При старте адаптер проверяет наличие устройства, список архитектур сборки, совместимость SM и тестовую операцию FP32. Совместимость драйвера и исполнение полной модели на конкретной карте нужно подтвердить отдельно. NVIDIA указывает для Linux нижнюю границу 525.60.13 в режиме minor compatibility CUDA 12.x с ограничениями. Совместимость зависит от уже установленного драйвера. [PyTorch 2.12](https://pytorch.org/blog/pytorch-2-12-release-blog/) · [NVIDIA CUDA 12.6](https://docs.nvidia.com/cuda/archive/12.6.0/cuda-toolkit-release-notes/index.html)

1. На тестовом GPU-узле используйте имеющийся драйвер и NVIDIA Container Toolkit. Получите UUID, версии драйвера и свободную VRAM командой `nvidia-smi --query-gpu=name,uuid,driver_version,memory.total,memory.used --format=csv`. Выберите одну карту со свободной памятью, по возможности вне текущей нагрузки OCR. Пробный запуск ниже строгий, чтобы результат CPU не попал в сравнение GPU.
2. После короткой выборки повторите нагрузку на типичных длинных разделах и при обычной нагрузке OCR. Смотрите пики процесса, общую занятость памяти, задержки обоих сервисов и частоту отклонённых запросов.
3. Начните с одного процесса на одной карте, batch 1 и ограничений, указанных выше. Оставьте CPU-образ доступным для отката. При включённом fallback адаптер переходит на CPU при недоступности CUDA на старте или поддерживаемой ошибке во время обработки. После ошибки весь запрос повторяется на CPU, а фактическое устройство видно в ответе. На действующем GPU OCR оставьте текущие драйвер и окружение.

```sh
GPU_UUID=GPU-REPLACE-WITH-CARD-UUID
docker run --rm --network none --gpus "device=$GPU_UUID" \
  --mount type=bind,src="$PWD/istoki-gliner-model",dst=/model,readonly \
  -e ISTOKI_GLINER_CHECKPOINT_DIR=/model -e ISTOKI_GLINER_DEVICE=cuda:0 \
  -e ISTOKI_GLINER_CPU_FALLBACK=false istoki-nlp:cu126 \
  python -m genealogy_extraction.benchmark --provider gliner25 --gold kozlovka-gold.json > gliner-gpu.json
```

До получения результатов на реальных текстах и измерений совместной нагрузки применяйте GLiNER2.5 только как экспериментальный источник предложений для ручного разбора.
