# slurm_diploma

## Локальный запуск Mattermost

```bash
cp .env.example .env
```

Заполните в `.env` пароль PostgreSQL (`POSTGRES_PASSWORD`, например сгенерированный
через `openssl rand -hex 24`) и пароль администратора (`MM_ADMIN_PASSWORD`,
минимум 8 символов).

```bash
docker compose up -d --build
docker compose logs -f app
```

После сообщения `Mattermost bot @diploma-bot is listening` откройте
[http://localhost:8065](http://localhost:8065). Войдите под пользователем
`admin` с паролем из `.env`. На чистой базе этот пользователь становится
системным администратором и владельцем бота `diploma-bot`.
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
приложение выпускает новый. Напишите боту в личные сообщения или добавьте его
в команду и канал, где хотите обращаться к нему через `@diploma-bot`.
Бот ответит «Я слушаю» и укажет ID корневого сообщения ветки. Для нового
сообщения он откроет ветку ответом под этим сообщением. Контейнер `app`
остаётся запущенным и слушает события Mattermost через WebSocket.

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
для локального запуска не требуются.

Для [встроенного MCP](https://kaneo.app/docs/core/integrations/mcp) используйте
`http://localhost:5173/api/mcp` и войдите через OAuth под
`kaneo-mcp@example.org`. Для `@kaneo/mcp` в режиме stdio используйте
`KANEO_API_URL=http://localhost:5173` на хосте или
`KANEO_API_URL=http://kaneo:5173` внутри сети Compose. Значение для
`KANEO_API_KEY` хранится в томе Docker.

```bash
docker compose run --rm --no-deps --entrypoint cat kaneo-init /run/kaneo-secrets/mcp-api-key
```
