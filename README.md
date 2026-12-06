# slurm_diploma

## Локальный запуск Mattermost

```bash
cp .env.example .env
```

Заполните в `.env` пароль PostgreSQL (`POSTGRES_PASSWORD`, например сгенерированный
через `openssl rand -hex 24`) и пароль администратора (`MM_ADMIN_PASSWORD`,
минимум 8 символов). Укажите email и пароль для `customer` в
`MM_CUSTOMER_EMAIL` и `MM_CUSTOMER_PASSWORD`, а для `support` в
`MM_SUPPORT_EMAIL` и `MM_SUPPORT_PASSWORD`. У администратора, `customer`
и `support` должны быть разные email. Добавьте эти переменные и в существующий `.env`.

```bash
docker compose up -d --build
docker compose logs -f app
```

После сообщения `Mattermost bot @diploma-bot is listening` откройте
[http://localhost:8065](http://localhost:8065). Войдите под пользователем
`admin` с паролем из `.env`. На чистой базе этот пользователь становится
системным администратором и владельцем бота `diploma-bot`.
При инициализации также создаются пользователи `customer` и `support` с ролью
`system_user`. При повторном запуске приложение использует уже созданные
учётные записи и сохраняет их текущие пароли.
В локальной конфигурации плагины отключены, чтобы Mattermost не создавал
служебного бота Calls.

Приложение запускается командой `python -m app` и при старте регистрирует
аккаунты через `mattermostdriver`. Модуль `app/core/settings.py` загружает
настройки приложения из `.env`. Переменные окружения имеют приоритет.
Зависимости объявлены в `pyproject.toml` и устанавливаются через `uv sync --locked`
при сборке образа.

При старте приложение получает токен API бота и сохраняет его в файл с правами
`0600`. В Compose файл находится в томе `app-secrets` по пути
`/run/app-secrets/mattermost-bot-token`. При повторном запуске приложение
проверяет и использует сохранённый токен. Если Mattermost его отклонил,
приложение выпускает новый. Бот принимает команды Kaneo в личных сообщениях
и при обращении через `@diploma-bot` в канале. Он отвечает в ветке сообщения.
Контейнер `app` слушает события Mattermost через WebSocket.

Конфигурация сервиса и скрипт инициализации находятся в `deploy/mattermost`.
Образ приложения собирается из корневого `Dockerfile`.

Для запуска приложения на хосте с уже работающим Mattermost используйте
`uv run --locked python -m app`. По умолчанию токен сохраняется в
`.secrets/mattermost-bot-token`. Путь можно задать через `MM_BOT_TOKEN_FILE`.

## Локальный запуск Kaneo

Добавьте в существующий `.env` значения из `.env.example`.

- `KANEO_DB_PASSWORD` — отдельный пароль роли базы Kaneo. Подойдёт результат `openssl rand -hex 24`.
- `KANEO_AUTH_SECRET` — постоянный секрет авторизации. Сгенерируйте его с помощью `openssl rand -hex 32`.
- `KANEO_ADMIN_PASSWORD` и `KANEO_MCP_PASSWORD` — разные пароли длиной не менее 8 символов.
- `KANEO_STORAGE_SECRET` — пароль S3-хранилища вложений. Подойдёт результат `openssl rand -hex 32`.
- `KANEO_PUBLIC_URL` — адрес Kaneo для ссылок на вложения. По умолчанию `http://localhost:5173`.

```bash
docker compose up -d --build
docker compose wait kaneo-init
```

Kaneo доступен по адресу [http://localhost:5173](http://localhost:5173).
Compose создаёт базу `kaneo` и её одноимённого владельца в существующем
PostgreSQL. При первом запуске создаются администратор
`kaneo-admin@example.org`, пространство `Slurm Diploma`, проект `Diploma`
и учётная запись `kaneo-mcp@example.org` с ролью `user` на уровне инстанса
и `member` в пространстве. Регистрация работает по приглашениям после
создания первого администратора. Почтовый сервер и внешние интеграции
для локального запуска не требуются. Файлы хранятся в SeaweedFS в отдельном
томе `kaneo-storage-data`.

### Команды бота и MCP-сервер

Бот выполняет команды в проекте `DIP` от имени `diploma-bot`. Задачи
в Kaneo создаёт и изменяет `kaneo-mcp@example.org` с API-ключом, сохранённым
при деплое. Все пользователи, которые могут написать боту, работают с одним
проектом и с полномочиями этой служебной учётной записи.

| Сообщение боту | Действие |
| --- | --- |
| `поиск отчёт.pdf` | Ищет по имени вложения или фрагменту описания без учёта регистра. Возвращает номера и статусы совпавших задач. |
| `статус DIP-42 In Progress` | Переводит задачу в указанную колонку, если она правее текущей. Принимает название или slug без учёта регистра. |
| `создать Название задачи` | Создаёт задачу в `To Do` и возвращает её номер и статус. Текст со второй строки становится описанием. До пяти файлов размером до 10 МиБ каждый можно вложить в то же сообщение. |

Перед переходом сервер читает текущий статус и порядок колонок проекта.
Можно перейти вперёд сразу через несколько колонок, например из `To Do` в
`Closed`. Переход назад или в текущую колонку отклоняется. При деплое стандартные колонки
`In Review` и `Done` получают названия `Preview` и `Closed`. Это сохраняет
идентификаторы колонок и статусы уже созданных задач.

Приложение запускает `python -m app.kaneo.server` как MCP-процесс через stdio.
Сервер предоставляет `search_tasks_by_filename`, `transition_task` и
`create_task`. В `create_task` обязательное поле `description`. Дополнительно
можно передать `title` и `files`, где у каждого файла есть `filename`,
`content_base64` и необязательное `content_type`.

Для другого MCP-клиента в локальном Compose можно запустить тот же сервер
командой `docker compose exec -T app /app/.venv/bin/python -m app.kaneo.server`.
Для запуска приложения на хосте с Kaneo задайте `KANEO_URL` и путь к ключу
через `KANEO_MCP_KEY_FILE`. Загрузка вложений должна выполняться из сети,
в которой доступен S3-адрес, используемый Kaneo для подписанных ссылок.

### Встроенный MCP Kaneo

Для [встроенного MCP](https://kaneo.app/docs/core/integrations/mcp) используйте
`http://localhost:5173/api/mcp` и войдите через OAuth под
`kaneo-mcp@example.org`. Для `@kaneo/mcp` в режиме stdio используйте
`KANEO_API_URL=http://localhost:5173` на хосте или
`KANEO_API_URL=http://kaneo:5173` внутри сети Compose. Значение для
`KANEO_API_KEY` хранится в томе Docker.

```bash
docker compose run --rm --no-deps --entrypoint cat kaneo-init /run/kaneo-secrets/mcp-api-key
```
