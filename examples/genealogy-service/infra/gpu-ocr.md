# GPU OCR в Backend «Истоков»

Backend отправляет запросы в существующий GPU Gateway через внутренний адрес
Central `http://172.24.0.1:18102`. Gateway принимает `POST /v1/ocr/{engine}`
с авторизацией Bearer и multipart-полем `file`. Ответ содержит `engine`, `scope`,
`text` и `model_version`.

| `OCR_NODE_ENGINE` | Модель | GPU | Вход |
| --- | --- | --- | --- |
| `manuscript` | Manuscript OCR | 0 | Целая страница |
| `crnn` | Russian CRNN | 1 | Одна строка PNG |
| `kansallis` | Kansallisarkisto | 2 | Одна строка PNG |

## Окружение Worker

```dotenv
BACKEND_TARGET=default
PROCESSING_ENABLED=true
PROCESSING_HANDLER=genealogy_api.pipeline:process
OCR_NODE_URL=http://172.24.0.1:18102
OCR_NODE_ENGINE=manuscript
OCR_NODE_TOKEN=
OCR_PAGE_TIMEOUT_SECONDS=180
OCR_NODE_COMPARE_ENGINES=[]
OCR_NODE_COMPARE_DOCUMENT_ID=
```

В примере значение `OCR_NODE_TOKEN` оставлено пустым. Токен Gateway подаётся из
защищённого окружения Worker. Для локального RapidOCR оставьте `OCR_NODE_URL`
пустым и используйте локальный профиль и веса. [Настройка RapidOCR](health-rapidocr.md)

## Сравнение для одного документа

Оставьте основной движок в `OCR_NODE_ENGINE`. Для сравнения задайте ID существующего
документа в `OCR_NODE_COMPARE_DOCUMENT_ID` и JSON-массив дополнительных движков, например
`OCR_NODE_COMPARE_ENGINES=["crnn","kansallis"]` при основном Manuscript. При очередной обработке
этого документа Worker запустит выбранные модели последовательно. По умолчанию список пуст.

Каждый результат хранится как отдельная неизменяемая версия страницы с `PageOutcome` v1.0.
Список `GET /api/v1/documents/{document_id}/results` содержит дополнительные версии с типом
`recognition_comparison:<engine>` и признаком `comparison_engine`. Их текст, координаты,
состояние, модель, версию и время можно прочитать из истории. Для просмотра нормализованного
результата передайте ID версии в
`GET /api/v1/documents/{document_id}/pages/{page_id}/ocr?version_id=...`.
Обычный просмотр OCR и автоматическое извлечение используют основной результат.

## Ошибки и ограничения

Для построчных моделей OCR-02 выделяет строки, сохраняет рамки в пикселях исходника,
а Backend соединяет ответы в порядке чтения. Пустая или неоднозначная разметка даёт ошибку
`LayoutUnavailable`. При ошибке запроса после нескольких строк Worker хранит уже полученный
текст как частичный результат. Ошибка дополнительной модели сохраняется в её версии
и не меняет основной результат. Результаты Manuscript содержат текст без координат строк.

Тайм-аут страницы применяется к одному проходу модели, включая все её запросы.
Общий бюджет задания `PROCESSING_TIMEOUT_SECONDS` охватывает все страницы и модели.
Gateway принимает до 32 МиБ, а код GPU Worker в `020e7e9` ограничивает отдельный запрос
20 МиБ. Backend использует меньший лимит для отправки. Значение `gpu-node-unversioned`
означает, что Gateway не передал идентификатор конкретной версии весов.

Перед переключением движков API должен уметь читать новые идентификаторы провайдеров.
Его можно обновить первым, затем отдельно Worker. Новых миграций PostgreSQL нет.
