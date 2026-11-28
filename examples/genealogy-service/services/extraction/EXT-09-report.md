# EXT-09. Qwen3-8B и модульная сборка «Истоков»

Ветка `devbridge/B/EXT-09` создана от локального `main` на `d8e6e45` (EXT-08.1). Локальная ссылка `origin/main` указывала на тот же коммит. Контекст и контрольная точка DevBridge созданы для модуля B. Backend и инфраструктура изменены в рамках явно запрошенной сквозной интеграции. Права в `devbridge.yaml` и закреплённые JSON-контракты сохранены.

## Извлечение и сопоставление

- Лёгкий HTTP-клиент вызывает отдельный `llama-server`. Он форматирует промпт через `/apply-template`, считает токены через `/tokenize` и генерирует ответ через `/v1/chat/completions`. Запрос отклоняется, если промпт и резерв ответа превышают бюджет. Клиент проверяет схему во всех режимах JSON, включая `off`.
- Первый этап использует существующие распознавание границ исторической записи, геометрию OCR, `ExtractionRequest`, `ExtractionResult`, `PersonMention`, `FactAssertion`, неизменяемые версии текста и обычные проекции API. Метрическая запись или двор отправляются целиком, если границы определены имеющимися метками и OCR-структурой. При неоднозначной структуре используется целая страница. Слишком длинная запись получает ошибку с кодом `QWEN_CONTEXT_EXCEEDED`.
- Цитаты сверяются по точным подстрокам в пределах исходной записи. Проверяются идентификаторы участников, привязка к версии текста, имена, значения и наличие цитаты второго участника у факта связи. Архивный снимок источника сохраняет существующий Backend. Факты получат `proposed`. Проверка дословности не устанавливает правильность интерпретации, полноту извлечения и принадлежность каждого признака конкретному человеку. Эти вопросы требуют проверки исследователя.
- Второй этап использует другой промпт и схему. Он оценивает до пяти кандидатов после существующей блокировки, проверки актуальности и ранжирования. Ответ содержит `same_person`, `different_person` или `uncertain`, аргументы и противоречия со ссылками на входные сведения. Результат возвращается как `proposed` и не записывается как решение исследователя. Для отдельной задачи `genealogy` используется существующий движок.
- API и OCR доступны при выключенной или недоступной Qwen. Задание извлечения получает `NLP_EXTRACTION_DISABLED`, `QWEN_UNAVAILABLE`, `QWEN_CONTEXT_EXCEEDED` или `QWEN_INVALID_OUTPUT`. Для временной ошибки используется существующий механизм повторов. Уже опубликованные OCR-артефакты и история результатов доступны через прежние маршруты.
- Natasha, Yargy, GLiNER2.5, PyTorch, Transformers и их экспериментальные зависимости исключены из стандартной сборки. Отдельный extra `genealogy-extraction[legacy]` и экспериментальный Dockerfile оставляют возможность ручного запуска прежних провайдеров. `pymorphy3` и `dateparser` используются другими действующими модулями сопоставления и Open List.

## Профили и команды сборки

Команды выполняются из корня репозитория. `OCR_COMPONENTS` задаётся при сборке, а `OCR_PROFILE` и `OCR_NODE_URL` выбирают провайдер при запуске. Для локального OCR сохраните существующее монтирование каталога и весов из `OCR_ASSETS_DIR` только для чтения.

| Профиль | Параметр сборки | Активация |
| --- | --- | --- |
| Backend с удалённым GPU OCR | `OCR_COMPONENTS=none` | Существующие `OCR_NODE_URL`, `OCR_NODE_ENGINE` и настройки доступа к Gateway |
| Backend с локальным RapidOCR | `OCR_COMPONENTS=rapidocr` | `OCR_PROFILE=rapidocr-cyrillic-cpu` и проверенные файлы `det.onnx`, `rec.onnx` |
| Backend с локальным Tesseract | `OCR_COMPONENTS=tesseract` | `OCR_PROFILE=print-cpu-pilot` и существующие языковые файлы |
| Самостоятельный OCR Runtime | `--target ocr-runtime` и выбранный `OCR_COMPONENTS` | Входная точка `python -m genealogy_ocr` |
| Экспериментальный OCR Runtime | `OCR_COMPONENTS=paddle`, `easyocr`, `metric` или `generative` | Соответствующий каталог и смонтированные веса |

`generative` включает локальные TrOCR и Qwen3-VL OCR. `rapidocr,tesseract` включает оба CPU-движка для ручного переключения. Старый `--target rapidocr` также собирает оба CPU-движка. Для удалённого GPU OCR клиент работает с прежним Gateway и его моделями manuscript, CRNN и Kansallis.

```sh
docker build -f examples/genealogy-service/apps/api/Dockerfile --build-arg OCR_COMPONENTS=none -t istoki-backend:ext09-min examples/genealogy-service
docker build -f examples/genealogy-service/apps/api/Dockerfile --build-arg OCR_COMPONENTS=rapidocr -t istoki-backend:ext09-rapid examples/genealogy-service
docker build -f examples/genealogy-service/apps/api/Dockerfile --target ocr-runtime --build-arg OCR_COMPONENTS=rapidocr -t istoki-ocr:ext09-rapid examples/genealogy-service
docker run --rm --network none --entrypoint python istoki-backend:ext09-min -m pip list
docker run --rm --network none --entrypoint python istoki-backend:ext09-rapid -m pip check
docker run --rm --network none istoki-ocr:ext09-rapid --help
```

Для проверки обоих Backend-образов задайте `GENEALOGY_API_DOCKER_IMAGE=istoki-backend:ext09-min` и `GENEALOGY_RAPIDOCR_DOCKER_IMAGE=istoki-backend:ext09-rapid`. Запустите `python -m pytest examples/genealogy-service/apps/api/tests/test_container_runtime.py -q`. Тест проверяет импорты, состав образов, права пользователя и CPU-провайдер ONNX. Для выпуска зафиксируйте digest базового образа и состояние Debian-репозитория. Теги базовых образов и системные пакеты могут изменяться.

## Запуск Qwen и настройки анализа

Используйте отдельно полученный GGUF Qwen3-8B в режиме Instruct без генерации рассуждений. Для первого прогона выберите Q4_K_M. Укажите каталог через `QWEN_MODELS_DIR`, имя файла через `QWEN_GGUF`, а digest официального CPU-образа `server` из выбранного релиза через `QWEN_RUNTIME_IMAGE`. Квантование меняется заменой файла и перезапуском отдельного сервиса. Профиль использует параметры llama.cpp из релиза b12754. [Qwen3-8B-GGUF](https://huggingface.co/Qwen/Qwen3-8B-GGUF) · [Docker-образы llama.cpp](https://github.com/ggml-org/llama.cpp/blob/master/docs/docker.md) · [Справочник b12754](https://github.com/ggml-org/llama.cpp/blob/b12754/tools/server/README.md).

Используйте отдельный файл окружения для изолированного запуска.

```sh
docker compose --env-file ./ext09.env -f examples/genealogy-service/infra/compose.yaml -f examples/genealogy-service/infra/compose.qwen.yaml --profile qwen up -d qwen
```

Для изолированного Backend подготовьте PostgreSQL по [инструкции развёртывания](../../infra/deployment.md) и задайте `PROCESSING_ENABLED=true`, `PROCESSING_HANDLER=genealogy_api.pipeline:process` и настройки выбранного OCR. Включите нужный NLP-этап отдельным флагом. Запустите API и Worker в той же сети.

```sh
docker compose --env-file ./ext09.env -f examples/genealogy-service/infra/compose.yaml -f examples/genealogy-service/infra/compose.qwen.yaml up -d --build api worker dispatcher
```

Задайте `QWEN__URL=http://qwen:8080` для контейнеров в той же сети Compose. Для установки на другом узле используйте доверенный внутренний HTTP(S)-адрес, доступный Backend. Сервис Compose не публикует порт на хост. `QWEN__MODEL` должен совпадать с алиасом `llama-server`.

| Настройка | Назначение и начальное значение |
| --- | --- |
| `NLP_EXTRACTION_ENABLED`, `NLP_MATCHING_ENABLED` | Независимые разрешения этапов, оба по умолчанию `false` |
| `QWEN__CONTEXT_TOKENS`, `QWEN__MAX_TOKENS` | Бюджет на слот 4096 и резерв на ответ 1536. При контексте 2048 уменьшите резерв или проверяйте короткие записи |
| `QWEN__TEMPERATURE`, `QWEN__JSON_MODE` | По умолчанию 0 и `schema`. Режимы `object` и `off` меняют ограничения на сервере, локальная проверка схемы сохраняется |
| `QWEN__TIMEOUT_SECONDS`, `QWEN__CONNECT_TIMEOUT_SECONDS` | По умолчанию 60 с на сетевой ввод-вывод и 3 с на установление соединения и ожидание слота |
| `QWEN__RETRIES`, `QWEN__PARALLEL_REQUESTS` | Один сетевой повтор и один запрос одновременно в каждом процессе Backend. Число слотов сервера ограничивает суммарный параллелизм |
| `QWEN_RAM_LIMIT`, `QWEN_CPUS` | Начальные ограничения 12 ГБ ОЗУ и 4 CPU для контейнера модели |

Для OCR документа отправьте `{"kind":"recognition"}` в маршрут `/process`. Для OCR страницы используйте `POST /api/v1/documents/{document_id}/pages/{page_id}/ocr/reprocess`. Для извлечения из сохранённого OCR или исправленного текста отправьте `{"kind":"extraction"}` в `POST /api/v1/documents/{document_id}/process`. Для OCR с извлечением используйте `{"kind":"integration"}`. Для второго этапа у исследователя доступен `POST /api/v1/mentions/{mention_id}/matches/assessment?limit=3`. Он использует уже индексированные извлечения. Для первого прогона задайте `limit=1` и измерьте задержку до настройки тайм-аутов API и Worker. При неполном индексе восстановите его через действующий `POST /api/v1/matches/index`.

## Испытания P104-100 и переключение production

1. Начните с CPU и одного слота. Проверьте запуск сервера, загрузку версии GGUF, извлечение на эталоне «Козловки», отдельно сверку пар, затем размер JSON, время выполнения и корректность ссылок на текст.
2. Для P104-100 используйте сборку CUDA 12.x с кодом для `sm_61`. В исходниках b12754 указана архитектура 61. CUDA 13 исключила офлайн-компиляцию для Pascal. Проверьте наличие `sm_61` в выбранном образе. Если оно отсутствует, соберите отдельный llama.cpp с `GGML_CUDA=ON` и `CMAKE_CUDA_ARCHITECTURES=61` на совместимой версии CUDA 12. [Исходная конфигурация CUDA b12754](https://github.com/ggml-org/llama.cpp/blob/b12754/ggml/src/ggml-cuda/CMakeLists.txt) · [Примечания к выпуску CUDA 13](https://docs.nvidia.com/cuda/archive/13.0.0/cuda-toolkit-release-notes/index.html#deprecated-architectures).
3. По `nvidia-smi --query-gpu=index,uuid,memory.total,memory.free --format=csv` выберите одну карту. В `QWEN_GPU_ID` укажите её UUID, в `QWEN_RUNTIME_IMAGE` указанный оператором digest проверенного CUDA-образа, а в `QWEN_GPU_LAYERS` начальное значение, например 12. Добавьте `-f examples/genealogy-service/infra/compose.qwen.pascal.yaml` после базового Qwen-overlay. Убедитесь по логам, что CUDA-бэкенд загрузился, выбрана ожидаемая карта и действительно выгружено заданное число слоёв. Сравните свободную VRAM до запуска, на прогреве и при длинном запросе. Уменьшайте число слоёв, контекст или параллелизм при нехватке памяти. `QWEN_GPU_LAYERS=0` оставляет вычисление на CPU. Профиль выделяет одну карту. Число слоёв и размер контекста управляют нагрузкой на VRAM. Жёсткого лимита VRAM этот профиль не задаёт.
4. На копии данных прогоните OCR отдельно, оба NLP-этапа и достижимые ошибки. Сверьте прежние артефакты, решения по персоналиям, подтверждённые связи, показатели точности и задержку. Затем согласуйте выбранные digest, каталог и флаги, проверьте откат конфигурации и отдельно запланируйте переключение. При остановке пилота отключите оба NLP-флага. Для существующего production до согласованного переключения сохраните текущий выпуск и конфигурацию.

## Проверки и ограничения

Тесты HTTP используют `httpx.MockTransport`. Эталонный фрагмент Козловки взят из `experiment/kozlovka-gold.json`. Модельные веса, Docker Engine и P104-100 в текущей среде недоступны. Фактическая сборка Docker, живой инференс RapidOCR/Qwen, качество извлечения и сопоставления Qwen и совместимость выбранного CUDA-образа требуют проверки в отдельной среде.

- Проверки адаптеров и OCR прошли. 41 тест успешен, 2 сценария реального OCR пропущены из-за отсутствия весов.
- Проверки API, Worker, двух этапов Qwen и протокола GPU Gateway прошли. 33 теста успешны, 1 вариант с PostgreSQL пропущен. Испытания использовали SQLite, FakeRedis и подставные HTTP-ответы. В тестах Qwen лемматизация подставлена, поскольку в локальной среде отсутствует `pymorphy3`. Блокировка кандидатов, ранжирование, версии артефактов и решения API проверялись действующим кодом.
- Отдельная проверка подтвердила создание API и импорт Worker/OCR в среде без Natasha, GLiNER2.5, PyTorch и Transformers. Проверены чтение переменных Qwen, структуры Compose YAML, синтаксис установочного скрипта, `stub-demo`, `ruff check .`, `ruff format --check .` и `git diff --check`.
- Набор извлечения и раскладки запустился в минимальном окружении. 18 тестов успешны, 94 legacy-сценария пропущены без дополнительных пакетов. Полный корневой набор и реальный запуск контейнеров остаются неподтверждёнными.

- В отдельном прогоне прошли 7 регрессионных тестов OCR Gateway, DOCX и продолжений записей. Из-за отсутствия `pymorphy3` этот прогон использовал подстановку на границе морфологического анализатора.
