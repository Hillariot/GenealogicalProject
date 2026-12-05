# GPU deployment

## Требования

Проверенная конфигурация:

- Linux и systemd.
- Две NVIDIA P104-100 по 8 ГиБ VRAM для NLP.
- Около 8 ГиБ системной оперативной памяти.
- Системный swap.
- Python 3.
- llama.cpp b12648, commit 44d50873b.
- CUDA runtime с поддержкой Pascal (SM 6.1).

GPU 0 в исходной конфигурации используется OCR.
Qwen размещается на GPU 1 и GPU 2.

## Размещение компонентов

Runtime llama.cpp:

    ~/istoki-tools/llama-b12648/runtime/

Модель:

    ~/istoki-models/qwen3.8-27b/Qwen3.8-27B-UD-IQ3_XXS.gguf

Агент:

    ~/istoki-qwen38-agent/

Веса и библиотеки runtime не входят в Git.
Перед восстановлением их необходимо получить отдельно.

Upstream llama.cpp:

https://github.com/ggml-org/llama.cpp

## Установка агента

Из директории experiments/qwen38-agent:

    mkdir -p ~/istoki-qwen38-agent
    cp agent.py context_memory.py aggregator.py \
       reviewer.py resolver.py run.sh \
       ~/istoki-qwen38-agent/

    mkdir -p ~/istoki-qwen38-agent/{cache,memory,results,review,logs}

    chmod +x ~/istoki-qwen38-agent/run.sh

## Установка службы

Выполнять на новом или подготовленном GPU-сервере.
Перед установкой проверить пути, номера GPU, наличие
модели и отсутствие конфликта на порту 18083.

На действующем сервере сначала сохранить старые
конфигурации и согласовать переключение.

    mkdir -p ~/.local/bin
    mkdir -p ~/.config/systemd/user
    mkdir -p ~/.config/systemd/user/istoki-qwen38.service.d

    install -m 755 deploy/start-qwen38.sh \
        ~/.local/bin/istoki-qwen38-start.sh

    install -m 644 deploy/istoki-qwen38.service \
        ~/.config/systemd/user/istoki-qwen38.service

    install -m 644 deploy/memory.conf \
        ~/.config/systemd/user/istoki-qwen38.service.d/memory.conf

    systemctl --user daemon-reload
    systemctl --user enable istoki-qwen38.service
    systemctl --user start istoki-qwen38.service

Для запуска пользовательской службы без активной
сессии требуется включённый systemd lingering:

    loginctl show-user "$USER" -p Linger

## Проверка

    systemctl --user status istoki-qwen38.service
    journalctl --user -u istoki-qwen38.service -n 50
    curl http://127.0.0.1:18083/health
    nvidia-smi

## Обработка документа

    ~/istoki-qwen38-agent/run.sh /path/to/document.txt

## Ограничения

Не включать RAM prompt cache и context checkpoints
без повторного нагрузочного тестирования.

На проверенной конфигурации эти механизмы
были отключены после событий cgroup OOM.

Restart=no предотвращает бесконечные перезапуски
службы после нехватки памяти.

Конфигурации Central, Edge, SSH-ключи, токены
и реальные данные пользователей не входят в Git.

Интеграция агентного модуля с Backend не завершена.
