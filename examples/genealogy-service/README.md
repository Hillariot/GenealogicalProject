# Genealogy Service — демонстрация DevBridge

Это локальная демонстрация контрактов, не веб-сервис.
Запуск после установки DevBridge: python demo.py
Затем: devbridge doctor; devbridge contracts; devbridge tasks.
Порядок для каждого участника: task claim → task update ready → task update in_progress → workspace snapshot → изменения своего модуля → workspace check → task update review → task update done.
Итог: devbridge report --run-tests. В общей папке согласуйте очередность контрольных точек.
