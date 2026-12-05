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
docker compose wait app
docker compose logs app
```

После сообщения `Mattermost accounts ready` откройте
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
приложение выпускает новый. Для работы с каналами добавьте бота в нужную
команду и каналы.

Для запуска приложения на хосте с уже работающим Mattermost используйте
`uv run --locked python -m app`. По умолчанию токен сохраняется в
`.secrets/mattermost-bot-token`. Путь можно задать через `MM_BOT_TOKEN_FILE`.
