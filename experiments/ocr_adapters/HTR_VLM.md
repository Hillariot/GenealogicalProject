# Экспериментальные HTR/VLM-адаптеры

Доступны `trocr-ru` (raxtemur/trocr-base-ru, строго одна строка) и `qwen3-vl-2b` (Qwen/Qwen3-VL-2B-Instruct, страница/область/строка). Это расширение существующего run_ocr/CLI и Result v1.0, не отдельный API. [Исследование и лицензии](../../docs/ocr/htr_vlm_review.md).

## Подготовка окружения и весов

**Ничего из нижеследующего не выполнялось автоматически.** Установка PyTorch/torchvision и загрузка checkpoint требуют отдельно согласованных диска/памяти/доступа. Сначала выбрать CPU либо совместимые PyTorch/torchvision CUDA wheels по [официальной инструкции PyTorch](https://pytorch.org/get-started/locally/), затем в изолированном экспериментальном venv установить requirements-generative.txt. Диапазоны — API target, не проверенный lock; реальное окружение закрепить после smoke-теста. torchvision нужен также для vision/video processor Qwen, даже если используются только изображения; версии torch и torchvision должны соответствовать официальной матрице. Код использует встроенные классы Transformers 4.57.x; совместимость реальных весов ещё не проверена.

После согласования ресурсов пользователь может явно получить проверенный snapshot по конкретному commit:

```text
hf download raxtemur/trocr-base-ru --revision EXACT_COMMIT --local-dir experiments/ocr_adapters/weights/trocr-ru --exclude '*.bin' 'tensorboard/*' 'examples/*'
hf download Qwen/Qwen3-VL-2B-Instruct --revision EXACT_COMMIT --local-dir experiments/ocr_adapters/weights/qwen3-vl-2b --exclude '*.bin'
```

EXACT_COMMIT нужно заменить реальным проверенным SHA. Сохранить upstream URL, commit, лицензии и выбранные файлы в журнал приобретения вне каталога snapshot (не секреты). Не использовать эти команды как автоматически исполняемый шаг тестов. HF CLI ставится отдельно; команда показана для ручной подготовки, не входит в adapter.

Нужен обычный self-contained каталог, а не symlink из HF cache: config.json, preprocessor_config.json, tokenizer/processor metadata, *.safetensors и index/shards при наличии. Нельзя смешивать processor от другой модели. Локальные файлы должны быть обычными файлами; хешируются веса, JSON/TXT/Jinja metadata. model_type проверяется, но это не доказательство соответствия checkpoint авторскому репозиторию. Повреждённые веса или отсутствующие tokenizer assets дадут failed от библиотеки. Ни remote code, ни pickle .bin не загружаются.

## Запуск

Из корня checkout, после установки проекта и ручной регистрации изображений по [benchmark README](../../tests/ocr_benchmark/README.md):

```text
python -m experiments.ocr_adapters.cli --benchmark-root tests/ocr_benchmark --weights-root experiments/ocr_adapters/weights --config experiments/ocr_adapters/configs/htr-vlm.json --engine qwen3-vl-2b --image-id REGISTERED_IMAGE_ID --output tests/ocr_benchmark/runs/vlm-pilot-001
```

REGISTERED_IMAGE_ID — существующий sample ID; примеры не регистрируют реальные фотографии автоматически. Для TrOCR выбрать `--engine trocr-ru` и **только отдельно зарегистрированные single-line crops**, созданные модулем подготовки. `input_scope=line` — декларация оператора, код не умеет доказать, что в растре ровно одна строка. Запуск обоих движков на одном входе допустим только для строки.

CPU задан явно. Для GPU изменить конфиг на device=cuda:0; при отсутствии CUDA — failed, автоматического fallback нет. Тайм-аут ограничивает изолированный worker; model loading входит в runtime. Выходной run-каталог должен быть новым. Нормальный import и inference не скачивают модели. Сохраняются прежние offline flags и socket block worker, не являющийся OS sandbox.

## Ограничения результата

Prompt запрещает модернизацию орфографии/имён, догадки, дополнения, пересказ. Для VLM принимается только JSON с единственным строковым полем transcription. Неправильный ответ и усечение -> partial, raw_response и errors сохраняются. Raw response нельзя оценивать как транскрипцию. Интерпретация не создаётся. Корректный JSON ещё не означает корректный исторический текст.

`regions=[]`: эти API-вызовы не дают достоверных координат. Не выдумываем confidence. Crop можно оценить как самостоятельную страницу benchmark; для связи с областью родительской страницы использовать уже записанную геометрию подготовки и явное соответствие, не сопоставлять по похожести текста. Лимиты max_pixels (Qwen) и max_new_tokens документируются в configuration; уменьшение разрешения может уничтожить мелкие буквы.

Тесты используют только синтетические изображения и заглушки. **Настоящие веса не запускались; опубликованных результатов качества этого адаптера нет.**

```text
python -m pytest tests/unit/test_ocr_adapters.py
```
