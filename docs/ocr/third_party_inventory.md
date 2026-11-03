# Реестр сторонних компонентов OCR/HTR/VLM

Проверено **3 ноября 2026 года**. Это список исследованных кандидатов, **не установленных зависимостей**, не SBOM готового сервиса и не разрешение на развёртывание. [Аналитический обзор и план испытаний](technology_review.md). Источники — официальные проекты, документация, карточки авторов и технические отчёты. Веса не скачивались; перед использованием закрепить release/revision и SHA-256.

## 1. Компоненты, повторное использование и лицензии

| Компонент | Что не придётся писать | Лицензия кода | Лицензия выбранных весов | Незакрытый вопрос |
|---|---|---|---|---|
| Tesseract 5 | CLI/API OCR, сегментация, TSV/hOCR/текст/PDF, обработка изображения; инструменты обучения в экосистеме | Apache-2.0 [T3] | tessdata_best/fast: Apache-2.0 [T3] | Сборка, режим rus, старые буквы, колонки |
| Iskra OCR orus | Готовое дообучение для дореформенной газетной печати | Репозиторий Apache-2.0 [I2] | Apache-2.0 явно включает модель [I1–I2] | Совместимость, codec, перенос с «Искры»; условия исходных данных отдельно |
| PaddleOCR / PaddlePaddle | Детектор, recognizer строк, JSON и визуализация; опциональные ориентация/выпрямление и fine-tuning | PaddleOCR и PaddlePaddle: Apache-2.0 [P6, R1] | Карточки Cyrillic v5 recognizer и v5 mobile detector: Apache-2.0 [P2–P3] | Закрепить оба артефакта и runtime; дополнительные модели проверять отдельно |
| EasyOCR | Reader, детекторы, CRNN, декодеры, bbox/confidence, custom network/trainer | Apache-2.0 [E3] | Отдельная явная лицензия cyrillic_g2.zip в просмотренных источниках не установлена | Условия архива проверить до поставки; g2 не покрывает весь дореформенный алфавит |
| CRAFT upstream в EasyOCR | Готовый детектор текста; EasyOCR подтверждает использование pretrained model | MIT в upstream [E5] | Отдельные условия файла craft_mlt_25k.pth не подтверждены | Не переносить автоматически Apache EasyOCR на upstream; сохранить notices |
| Kraken >= 7.1 | Baseline-сегментация, reading order, строковый HTR, ketos training/evaluation, PAGE XML/ALTO/hOCR | Apache-2.0 [K3] | Выбранная historical medium, Zenodo v1: Apache-2.0 [K4] | Домены/codec, совместимость; лицензию выбранных сегментационных весов учитывать отдельно |
| Qwen2.5-VL-7B-Instruct | Готовая VLM, processor/tokenizer и обработка локальных изображений через Transformers | Рекомендуемый runtime Transformers: Apache-2.0 [V6] | Apache-2.0 официальной карточки конкретных 7B Instruct [V2] | Память, пропуски/выдумки, старые буквы; другие размеры/квантовки отдельно |
| Qwen3-VL-8B-Instruct | Второй VLM-кандидат и готовый processor | Qwen3-VL и Transformers: Apache-2.0 [V5–V6] | Apache-2.0 официальной карточки [V3] | Русский OCR и исторический домен требуют проверки; backend/память |

Все кандидаты с проверенными открытыми весами допускают локальную работу после подготовки окружения. Публикация файла не означает проверенный запуск на Windows или воспроизводимость обучения. Лицензия модели не предоставляет автоматически права на исходные архивные фотографии и все обучающие данные; часть корпуса Kraken закрыта. При распространении учитывать LICENSE/NOTICE и изменения для Apache-2.0, уведомление для MIT. Это технический учёт объявленных условий, не юридическое заключение.

## 2. Артефакты для последующего пилота

| Приоритет | Точные веса и происхождение | Доступность по странице автора | Роль/граница |
|---|---|---|---|
| Газеты, основной | tessdata_best/rus.traineddata; fast как дополнительный вариант [T1] | Официальный публичный GitHub | Современный русский baseline, не доказанный исторический OCR |
| Газеты, основной | AButon-8/iskra_ocr/orus.traineddata [I1, I3] | Публичный GitHub, около 11.2 MB | Обучение на «Искре» 1900–1905; не HTR |
| Газеты, основной | PaddlePaddle/cyrillic_PP-OCRv5_mobile_rec [P2] | Публичные файлы HF; документация: 7.7 MB inference-модели [P5] | Recognizer; выбранный inference.yml содержит старые буквы |
| Газеты, основной | PaddlePaddle/PP-OCRv5_mobile_det [P3] | Официальная карточка и файлы HF | Детекция; сама не читает русский |
| Дополнительный | EasyOCR cyrillic_g2.pth + craft_mlt_25k.pth [E1] | Официальные release URLs перечислены в config.py | Ограничение алфавита и незакрытый учёт весовых лицензий |
| Будущий HTR | Kraken historical PP-OCRv6 medium.safetensors, DOI 10.5281/zenodo.21788410, v1 [K4] | Zenodo, 63.8 MB, ~15.92M параметров | Основа baseline/fine-tuning; не PaddleOCR default с похожим названием |
| VLM, дополнительный | Qwen/Qwen2.5-VL-7B-Instruct [V2, V4] | Публичные safetensors; репозиторий около 16.6 GB | Первый VLM: русский в OCR-данных подтверждён отчётом |
| VLM, резервный | Qwen/Qwen3-VL-8B-Instruct [V3–V4] | Публичные safetensors; репозиторий около 17.5 GB | Второе сравнение; русский исторический домен не подтверждён |

Дисковый объём не равен RAM/VRAM. Плановые бюджеты с оговорками — в разделе 4 обзора. Требования обучения с нуля не являются требованиями inference. Минимальная память и скорость на наших страницах не измерялись.

## 3. Ресурсы существующего репозитория

| Ресурс | Переиспользование | Ограничение |
|---|---|---|
| src/devbridge/storage, config.safe_path | Проверенные относительные пути и атомарная запись | Инфраструктура координации, не готовое ML-хранилище |
| ContractManager, contracts и pins | JSON Schema, версии, контрольные суммы, согласования | Новый общий OCR-контракт требует отдельного согласования всех участников |
| Document / DocumentPage | Тип источника, IDs, исходный текст, ссылка на изображение | Нет геометрии OCR и model provenance |
| ProcessingJob | recognition/extraction и статусы | Нет исполняющего worker/очереди; схема не равна сервису |
| PersonMention / FactAssertion / Source | Цитаты и связь с первоисточником | Извлечение не реализовано; confidence требует собственной семантики |
| T-B, направление B | Уже выделены recognition/extraction и допустимые пути | T-B не назначена и посвящена заглушкам; новый объём работ не согласован автоматически |

Не нужны собственные detector, CRNN/CTC, базовая HTR-сеть, VLM или XML-экспорт. Нужны тонкие адаптеры, журнал опыта, геометрия преобразований, правила транскрипции и ручная оценка. Для трёх фото разворачивать платформу аннотации не требуется. Kraken документирует интеграцию с eScriptorium; исследовать её отдельно при росте разметки, без развёртывания сейчас. [K5]

## 4. Первичные источники и проверенные утверждения

### Tesseract

- **T1:** [Официальные traineddata и языки](https://tesseract-ocr.github.io/tessdoc/Data-Files.html), [tessdata_best](https://github.com/tesseract-ocr/tessdata_best), [tessdata_fast](https://github.com/tesseract-ocr/tessdata_fast). Подтверждение rus, различий наборов и LSTM-режима; не прогноз качества наших фото.
- **T2:** [FAQ: handwriting и форматы](https://tesseract-ocr.github.io/tessdoc/FAQ.html), [подготовка изображения и segmentation](https://tesseract-ocr.github.io/tessdoc/ImproveQuality.html). Движок рассчитан прежде всего на печать.
- **T3:** [LICENSE Tesseract](https://github.com/tesseract-ocr/tesseract/blob/main/LICENSE), [LICENSE best](https://github.com/tesseract-ocr/tessdata_best/blob/main/LICENSE), [LICENSE fast](https://github.com/tesseract-ocr/tessdata_fast/blob/main/LICENSE). Apache-2.0 кода и этих наборов весов проверены отдельно.

### Iskra OCR

- **I1:** [Авторский репозиторий и README](https://github.com/AButon-8/iskra_ocr). Прямое указание русской дореформенной орфографии, газетного обучения и доступной модели. Авторские метрики не считать оценкой пользовательских источников.
- **I2:** [LICENSE Iskra](https://github.com/AButon-8/iskra_ocr/blob/main/LICENSE). Явно упомянут fine-tuned OCR model под Apache-2.0.
- **I3:** [Опубликованный orus.traineddata](https://github.com/AButon-8/iskra_ocr/blob/main/orus.traineddata). Наличие/размер файла проверены по странице, без скачивания.

### PaddleOCR

- **P1:** [OCR pipeline: версии, языки, локальные пути](https://www.paddleocr.ai/main/en/version3.x/pipeline_usage/OCR.html). Русский указан у v5; default v6 не следует автоматически считать русским recognizer.
- **P2:** [Карточка cyrillic_PP-OCRv5_mobile_rec](https://huggingface.co/PaddlePaddle/cyrillic_PP-OCRv5_mobile_rec). Apache-2.0 weights, CPU/GPU примеры и inference.
- **P3:** [Карточка PP-OCRv5_mobile_det](https://huggingface.co/PaddlePaddle/PP-OCRv5_mobile_det). Apache-2.0 weights; детектор отделён от recognizer. Рукописная детекция не доказывает русский HTR.
- **P4:** [inference.yml выбранных весов, revision 712d2d65556ccc1ea7b5d2bb232b018838b6a3ab](https://huggingface.co/PaddlePaddle/cyrillic_PP-OCRv5_mobile_rec/blob/712d2d65556ccc1ea7b5d2bb232b018838b6a3ab/inference.yml). Проверены старые буквы. [Общий cyrillic_dict.txt](https://github.com/PaddlePaddle/PaddleOCR/blob/main/ppocr/utils/dict/cyrillic_dict.txt) имеет другой состав и не заменяет конфигурацию конкретной модели.
- **P5:** [Text Recognition Module](https://www.paddleocr.ai/main/en/version3.x/module_usage/text_recognition.html). Размеры, окружение, модели. MB весов не являются RAM; точность на внутреннем multilingual dataset не переносится на исторические источники.
- **P6:** [Официальный PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR), [LICENSE](https://github.com/PaddlePaddle/PaddleOCR/blob/main/LICENSE).
- **R1:** [Apache-2.0 лицензия runtime PaddlePaddle](https://github.com/PaddlePaddle/Paddle/blob/develop/LICENSE).

### EasyOCR и upstream

- **E1:** [config.py: языки, release URLs и characters cyrillic_g2](https://github.com/JaidedAI/EasyOCR/blob/master/easyocr/config.py), [ru_char.txt](https://github.com/JaidedAI/EasyOCR/blob/master/easyocr/character/ru_char.txt). Вывод о пропущенных старых буквах относится к выбранной g2, не ко всем custom network.
- **E2:** [README EasyOCR](https://github.com/JaidedAI/EasyOCR). Handwritten support в планах; указаны CRAFT pretrained model и CRNN training framework.
- **E3:** [LICENSE кода](https://github.com/JaidedAI/EasyOCR/blob/master/LICENSE), [официальный Model Hub](https://www.jaided.ai/easyocr/modelhub/). Наличие весов подтверждено, отдельные условия каждого архива не установлены. Нельзя подменять весовую лицензию лицензией Python-пакета.
- **E4:** [Reader API](https://www.jaided.ai/easyocr/documentation/). gpu, local storage, download_enabled, batch_size, canvas, allowlist, detect/recognize.
- **E5:** [CRAFT-pytorch upstream](https://github.com/clovaai/CRAFT-pytorch), [MIT LICENSE](https://github.com/clovaai/CRAFT-pytorch/blob/master/LICENSE). MIT кода проверена; отдельная лицензия конкретного весового файла остаётся вопросом.

### Kraken

- **K1:** [Changelog 7.1](https://kraken.re/main/changelog.html). Исторические PP-OCRv6 base models и Russian в языковой оценке. Внешние метрики не используются как прогноз.
- **K2:** [ОС и установка](https://kraken.re/main/getting_started.html), [CPU/CUDA/MPS, precision, batch](https://kraken.re/main/user_guide/inference.html). Нативная установка Windows в инструкции не подтверждена.
- **K3:** [Репозиторий](https://github.com/mittagessen/kraken), [Apache-2.0 LICENSE](https://github.com/mittagessen/kraken/blob/main/LICENSE). Не переносить устаревшие сведения о лицензиях других выпусков на выбранный.
- **K4:** [Historical medium: карточка и файлы, Zenodo v1](https://zenodo.org/records/21788410). Apache-2.0; русский через закрытые корпуса/синтетику, разные правила транскрипции. Оценка не разделяет документы train/test; перенос на новые дела не доказан.
- **K5:** [Функции и интеграции](https://kraken.re/main/index.html), [recognition training](https://kraken.re/main/user_guide/training_recognition.html), [управление моделями](https://kraken.re/main/user_guide/models.html). Код и формат готовы; условия каждого нового model artifact проверять независимо.

### VLM/runtime

- **V1:** [Qwen2.5-VL Technical Report, OCR Data](https://arxiv.org/html/2502.13923v1). Русский прямо перечислен среди языков OCR-данных; исторический русский HTR отсюда не следует.
- **V2:** [Qwen2.5-VL-7B-Instruct, официальная карточка](https://huggingface.co/Qwen/Qwen2.5-VL-7B-Instruct). Apache-2.0, safetensors, локальные изображения, min_pixels/max_pixels. Старые установочные примеры не заменяют фиксацию совместимого окружения.
- **V3:** [Qwen3-VL-8B-Instruct, официальная карточка](https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct), [технический отчёт](https://arxiv.org/html/2511.21631v1). Заявлено 32 OCR-языка; явное подтверждение русского списка/русской исторической специализации в просмотренных разделах не найдено.
- **V4:** [Файлы Qwen2.5-VL-7B](https://huggingface.co/Qwen/Qwen2.5-VL-7B-Instruct/tree/main), [файлы Qwen3-VL-8B](https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct/tree/main). Публикация и дисковый объём, без загрузки весов и локального замера.
- **V5:** [Код Qwen3-VL](https://github.com/QwenLM/Qwen3-VL), [Apache-2.0 LICENSE](https://github.com/QwenLM/Qwen3-VL/blob/main/LICENSE). Другие модели/квантовки лицензируются независимо.
- **V6:** [Transformers LICENSE](https://github.com/huggingface/transformers/blob/main/LICENSE). Apache-2.0. Также учитывать лицензии выбранных PyTorch/CUDA/других backend; полный транзитивный SBOM возможен после фиксации окружения.

## 5. Перед последующей установкой

Зафиксировать версию кода и SHA-256 каждого recognizer/detector/segmentation/processor, лицензию, notices и происхождение. Неизвестные условия оставлять неизвестными; upstream MD5 не выдавать за нашу проверку SHA-256. У EasyOCR код лицензирован явно, учёт конкретных весовых архивов остаётся открытым.

Подготовку весов отделить от inference и тестов, после неё проверить автономность без сети. Не коммитить веса, фотографии и .devbridge; не добавлять сетевые тесты. Память измерять при одинаковых resolution/batch/dtype и лимите генерации. Текущий статус: источники и опубликованные условия изучены; локальный inference, точность, скорость и полный dependency audit не выполнялись.
