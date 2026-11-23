# FIX-01 — Итоговая проверка загрузки и авторизации

Дата: 23 ноября 2026 года. Повторная проверка в существующей ветке `fix/ui-functional-improvements`. Функциональные исправления готовы к следующему этапу; production-приёмка ограничена пунктами 7–8. Общий pytest-прогон завершён успешно.

## 1. Обнаруженные проблемы

На первом этапе установлено, что frontend терял токен из памяти при обновлении страницы, не восстанавливал серверную сессию и разрешал файлы по MIME либо расширению. Backend игнорировал расширение и поддерживал только JPEG/PNG/TIFF. Ошибки изображения были на английском, на входе отсутствовала кликабельная почта поддержки.

Повторная проверка выявила конкретные недочёты:

- В доступной копии frontend-зависимостей отсутствовал объявленный lockfile пакет cytoscape. Это мешало полной сборке и тестам дерева.
- После смены cookie-сессии в другой вкладке фокус обновлял только `/auth/me`. CSRF и срок оставались от старой сессии; изменяющие запросы могли постоянно получать 403. Ошибка повторного восстановления сессии не уведомляла активный UI о 401. Поздний 401 от старого запроса мог очистить уже восстановленную новую сессию.
- Compose не передавал `AUTH_COOKIE_SECURE` в контейнер. Поэтому описанное исключение для локального HTTP через infra/.env не действовало.
- WebP/BMP успешно проходили загрузку, но прежний входной whitelist существующего OCR-адаптера их отклонял до уже имеющегося преобразования в PNG. Это подтверждено тестом настоящей загрузки и конвертации: до исправления 3 формата проходили, 2 отклонялись.

Приложенное ТЗ использовано как требования к результату, а не как команда расширить FIX-01. ТЗ не изменялось. В ТЗ указан `genealogy.barbarisnetwork.com`, в запросе — `genealogical.barbarisnetwork.com`; домены и production не проверялись и не менялись.

## 2. Реализованные исправления

Сохранены основные исправления первого этапа: frontend проверяет расширение/пустоту/лимит; backend — расширение, сигнатуру, Pillow verify, полное декодирование, размер и соответствие фактическому формату. Разрешены `.png`, `.jpg`, `.jpeg`, `.tif`, `.tiff`, `.webp`, `.bmp` без учёта регистра. Алиасы JPG/JPEG и TIF/TIFF эквивалентны. Отказ содержит понятное русское сообщение и не создаёт документ, страницу, метаданные файла или OCR-задачу; временные staging-файлы удаляются. Добавление некорректной страницы не изменяет имеющиеся страницы.

Сохранён многостраничный документ из отдельных страниц через `/documents/{id}/pages`, а также прежний запрет многокадрового файла на одну страницу. Оригиналы сохраняются без перекодирования. На входе показана ссылка `support@barbarisnetwork.com` с `mailto:support@barbarisnetwork.com` в прежнем оформлении.

При повторной проверке внесены только подтверждённые точечные исправления:

- На фокусе и при 403 frontend заново получает SessionRead: синхронизирует пользователя, CSRF и исходный срок текущей cookie-сессии. 401 при восстановлении активной сессии очищает защищённое состояние. Поздний 401 запроса из предыдущей сессии возвращает сообщение о смене сессии и не завершает новую. Изменяющие запросы автоматически не повторяются.
- В Compose добавлена передача `AUTH_COOKIE_SECURE` с безопасным default true и пояснения в .env.example/документации. Реальная .env и конфигурация сервера не изменялись.
- В существующем OCR-адаптере расширен только список допустимых входных форматов: WebP/BMP проходят то же существующее RGB→PNG преобразование. Алгоритмы, модели, веса, режимы цвета, ограничения кадров, порядок обработки и исходные хеши не менялись. Это проверка входа, а не новая реализация OCR.

Правки выполнялись последовательно, с локальными context/checkpoint для platform и отдельной задачи `FIX-01-INPUT` направления recognition. Контракты и devbridge.yaml не менялись; локальные receipts не являются подтверждением личности или GitHub review.

## 3. Изменённые файлы

Полный состав незакоммиченного FIX-01 относительно HEAD:

- `FIX-01-report.md`
- `examples/genealogy-service/apps/api/docs/auth-operations.md`
- `examples/genealogy-service/apps/api/docs/uploads.md`
- `examples/genealogy-service/apps/api/src/genealogy_api/auth.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/config.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/file_storage.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/routes/auth.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/routes/documents.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/schemas/auth.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/services/auth.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/services/documents.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/session_cookies.py`
- `examples/genealogy-service/apps/api/tests/test_extraction_pipeline.py`
- `examples/genealogy-service/apps/api/tests/test_fix01.py`
- `examples/genealogy-service/apps/api/tests/test_uploads.py`
- `examples/genealogy-service/apps/web/README.md`
- `examples/genealogy-service/apps/web/src/App.tsx`
- `examples/genealogy-service/apps/web/src/api/client.ts`
- `examples/genealogy-service/apps/web/src/api/openapi.json`
- `examples/genealogy-service/apps/web/src/api/schema.d.ts`
- `examples/genealogy-service/apps/web/src/api/types.ts`
- `examples/genealogy-service/apps/web/src/auth/AuthProvider.tsx`
- `examples/genealogy-service/apps/web/src/components/UploadForm.tsx`
- `examples/genealogy-service/apps/web/src/pages/Login.tsx`
- `examples/genealogy-service/apps/web/tests/archive-client.test.ts`
- `examples/genealogy-service/apps/web/tests/auth.test.tsx`
- `examples/genealogy-service/apps/web/tests/backend/client.test.ts`
- `examples/genealogy-service/apps/web/tests/backend/fixture.py`
- `examples/genealogy-service/apps/web/tests/backend/workflow.test.tsx`
- `examples/genealogy-service/apps/web/tests/client.test.ts`
- `examples/genealogy-service/apps/web/tests/match-client.test.ts`
- `examples/genealogy-service/apps/web/tests/persons-client.test.ts`
- `examples/genealogy-service/apps/web/tests/relationship-client.test.ts`
- `examples/genealogy-service/apps/web/tests/upload.test.tsx`
- `examples/genealogy-service/infra/.env.example`
- `examples/genealogy-service/infra/README.md`
- `examples/genealogy-service/infra/compose.yaml`
- `examples/genealogy-service/services/recognition/src/genealogy_ocr/adapters.py`
- `examples/genealogy-service/tasks/FIX-01-INPUT.json`
- `examples/genealogy-service/tasks/FIX-01.json`

`package.json` и `package-lock.json` не изменены. Модели генеалогических данных и общие версии контрактов сохранены. Удаление документов и исправление навигации не выполнялись.

## 4. Авторизация и совместимость развёртывания

Используется прежняя серверная AuthSession с непрозрачным случайным токеном и SHA-256 verifier в БД. Каждый запрос проверяет срок, активность и актуальность пароля/роли. Новая система хранения сессий и миграция не добавлялись; Bearer API для небраузерных клиентов сохранён.

Браузерный JSON login с `X-Session-Mode: cookie` получает пользователя, срок и CSRF без access_token в JSON. Сервер устанавливает host-only `__Host-istoki_session`: HttpOnly, Secure, SameSite=Lax, Path=/, ограниченные Max-Age/Expires. Срок по умолчанию 3600 секунд (допустимо 60..86400), без скользящего продления. При старте `/api/v1/auth/session` восстанавливает сессию до показа защищённого интерфейса. Все запросы используют `credentials: same-origin`; чувствительные токены не хранятся в localStorage/sessionStorage/IndexedDB.

Cookie-мутации, multipart и logout требуют `X-CSRF-Token`, связанный HMAC-SHA256 с verifier именно этой сессии. Отсутствующий, поддельный и чужой CSRF дают 403. Login защищён нестандартным заголовком и Fetch Metadata; CORS не допускает cookie credentials или эти нестандартные заголовки для сторонних origins. Logout удаляет серверную сессию и истекает cookie; replay получает 401. При сетевой ошибке UI сообщает об отсутствии подтверждения и позволяет повторить выход.

Изучены `infra/compose.yaml`, `compose.rapidocr.yaml`, `infra/.env.example`, API Dockerfile/Settings, Vite config, web .env.example и документация:

- Compose публикует API только на 127.0.0.1:8000 (порт настраиваемый); PostgreSQL/Redis не публикуются на host. Frontend и HTTPS ingress отдельными сервисами Compose не описаны.
- Docker запускает Uvicorn с `--no-proxy-headers`. Это совместимо с HTTPS на Nginx и HTTP upstream: Secure определяется AUTH_COOKIE_SECURE=true, а не X-Forwarded-Proto. Подменённый forwarded header не снимает Secure — это проверено API-тестами.
- Передача AUTH_COOKIE_SECURE проверена статически через YAML→подстановку→реальные Settings: default true даёт `__Host-istoki_session`; явное false для локального HTTP даёт `istoki_session_local`. Общая environment mapping применяется к api/worker/dispatcher. Это не Docker runtime-тест: Docker CLI недоступен.
- Vite dev проксирует `/api` на backend и сохраняет same-origin модель. Для локального HTTP нужно явно false на backend; при HTTPS оставить true. Статический `vite preview` сам по себе не заменяет ingress, обслуживающий `/api`.
- Nginx-конфигураций в отслеживаемых файлах репозитория нет. Поэтому фактические proxy_pass, маршрутизация, заголовки, cache и cookie rewriting не подтверждены. Production-сервер и его конфигурация не опрашивались.

## 5. Восстановление зависимостей и тесты

Выполнен `npm ci --ignore-scripts --no-audit --no-fund --prefer-offline` с существующим lockfile. Песочница первоначально возвращала ENOTFOUND для registry.npmjs.org; установка успешно повторена с разрешённым сетевым доступом. Сеть использовалась для восстановления зависимостей, не для тестов или обращения к production.

Установлены 193 пакета; версии каждого установленного пакета сверены с lockfile: расхождений 0. Cytoscape — **3.35.0**, как в lockfile. SHA-256 package-lock.json до/после:

`77e536722ddb0a22a97de041b1d62b723493010877e95e05d79f250a17401a0b`

Смена версий, обновление lockfile, установка новых моделей или инфраструктуры не выполнялись. `node_modules` и собранный `dist` оставлены в игнорируемых каталогах frontend. Проверки используют локальный `.verification/fix01-venv` (Python 3.12.14); временные репозитории/данные изолированы. Для asyncio и loopback-тестов использован разрешённый запуск вне ограничений песочницы.

Добавлены воспроизводящие frontend-тесты обновления CSRF при смене cookie в другой вкладке, 401 при восстановлении активной сессии и позднего ответа от предыдущей сессии. Все три сначала падали, после исправления проходят. Добавлены пять проверок загрузка→существующий OCR input adapter для PNG/JPEG/TIFF/WebP/BMP: реальные загрузка/декодирование/конвертация/оригинальные хеши, inference и доступ к весам заменены stub. Это не проверка качества реального OCR.

Сохранены проверки всех расширений/алиасов, ошибочных файлов, отсутствия записей/OCR-задач при отказе, cookie flags/CSRF/replay/expiry/disabled, Secure при HTTP upstream, reload/reopen/logout и ссылки поддержки. Сквозные web-сценарии используют настоящий FastAPI и временную SQLite.

## 6. Фактические результаты повторной проверки

| Проверка | Результат |
|---|---|
| `npm ci` строго по lockfile | **passed**, 193 пакета, cytoscape 3.35.0, lockfile неизменён |
| Полный `npm run build` (TypeScript `tsc -b` + Vite) | **passed**, включая отдельный bundle дерева |
| Полный `npm test` без исключений | **152 passed**, 20 файлов, включая компоненты/граф дерева |
| `vitest.backend.config.ts` | **2 passed, 1 skipped** (выделенный PostgreSQL не настроен) |
| `vitest.workflow.config.ts` | **2 passed**, настоящий локальный FastAPI/SQLite, восстановление cookie-сессии |
| Полный API `python -m pytest examples/genealogy-service/apps/api/tests -q` | **261 passed, 302 skipped**, 22 предупреждения |
| Проверка загрузка→OCR input conversion для 5 форматов | **5 passed, 5 skipped**; входит в полный API-прогон, не суммировать |
| Root OCR adapter/package/provider regression | **50 passed, 2 skipped** (реальные модели не заданы) |
| Полный root `python -m pytest -q` | **344 passed, 4 skipped** (опциональные реальные OCR-профили) |
| `python -m ruff check .` | **passed** |
| `python -m ruff format --check .` | **passed** |
| Prettier изменённых frontend-файлов | **passed** |
| Полный `npm run format:check` | **failed**, только исходное форматирование неизменённого `src/styles.css` |
| Статическая Compose/Settings проверка cookie-настройки | **passed** для HTTPS default и явного локального HTTP override |
| `git diff --check` | **passed** |

Все результаты таблицы относятся к повторной проверке текущих исходников. Отказы и пропуски не объявляются успехом.

## 7. Что осталось непроверенным

Выделенные `GENEALOGY_TEST_POSTGRES_URL`, `GENEALOGY_TEST_REDIS_URL`, `GENEALOGY_WEB_TEST_POSTGRES_URL` не настроены. Прямые подключения к 127.0.0.1:5432 и :6379 с коротким timeout вне песочницы не установились. Docker/psql/redis-cli не найдены в PATH. Новые контейнеры/сервисы/БД не создавались. Поэтому не подтверждены:

- PostgreSQL-specific транзакции, блокировки, ограничения/миграции и конкурентные сценарии, пропущенные API suite.
- Реальный Redis/RQ, worker/dispatcher процессы, outbox/redelivery и восстановление после отказа реального Redis. Fakeredis/SQLite проверки не считаются подтверждением этих сценариев.
- Реальное распознавание всеми профилями, качество OCR и полная обработка реальных пользовательских источников. Существующие ограничения цветовых режимов и кадров OCR сохранены.
- Работа браузера через фактический HTTPS/Nginx ingress, его настройки и перезапуск контейнеров в развёрнутом окружении.

Из оставшихся локальных проверок не проходит общий Prettier из-за исходного styles.css. Этот файл не менялся; проблема не блокирует функциональный FIX-02, но общий style check пока не зелёный.

## 8. Перед production-развёртыванием

Необходимо отдельно:

1. Проверить фактический Nginx: frontend и `/api/v1` на одном HTTPS origin, сохранение `/api` prefix, Cookie/Set-Cookie/X-Session-Mode/X-CSRF-Token, отсутствие cookie Domain rewriting и кеширования приватных ответов. Не выводить сессионные данные в логи.
2. Оставить AUTH_COOKIE_SECURE=true при HTTPS, даже с HTTP upstream. Применять обновлённые frontend/backend совместно. После перехода со старого Bearer frontend нужен один login для выдачи cookie.
3. Выполнить браузерный HTTPS smoke: login, reload/reopen, смена вкладки/сессии, upload, CSRF отказ, logout, replay/expiry. Проверить HttpOnly/Secure/SameSite/Max-Age в настоящем браузере и сохранение сессии при штатном рестарте приложения с прежней БД.
4. На выделенных безопасных PostgreSQL/Redis запустить пропущенные интеграционные сценарии и проверки восстановления; не использовать production-БД как тестовую. Отдельно проверить реальные OCR-профили.
5. Учесть незелёный общий Prettier styles.css согласно принятому процессу выпуска.

Новой миграции для FIX-01 нет. Изменение production Nginx не выполнялось и без его конфигурации не утверждается необходимым либо ненужным. Локальный Compose/env template исправлен; применение к серверу в эту работу не входит.

## 9. Git и заключение

Ветка: `fix/ui-functional-improvements`. Git HEAD SHA: `7e3f0e201199d6a37acc5e2edd040524cfa07fd2`. Исходная локальная main и история сохранены. Commit, push, merge, PR и deployment в рабочем репозитории не выполнялись; Git-тесты работали только со своими временными локальными репозиториями. Production-сервер/БД/настройки не изменялись, пользовательские данные не удалялись, секреты в отчёт не включены.

Полная frontend-сборка и тесты дерева теперь подтверждены. Обнаруженные функциональные регрессии исправлены и покрыты тестами. **К FIX-02 можно переходить без дополнительных изменений функциональности FIX-01**; это не является разрешением на production-развёртывание. Перед ним остаются отдельные проверки из пункта 8.
