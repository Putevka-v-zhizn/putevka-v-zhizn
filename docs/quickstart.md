---
title: "Локальный запуск"
description: "Полный локальный запуск проекта с Docker, Python, базой данных, админкой и тестовыми пользователями."
---

# Локальный запуск

Этот гайд рассчитан на запуск проекта с нуля на локальной машине. Основной рекомендуемый путь — Docker Compose, потому что он поднимает PostgreSQL и web-контейнер одинаково для всех разработчиков. Запуск напрямую через Python тоже описан ниже.

## 1. Что должно быть установлено

Проверь инструменты:

```powershell
git --version
docker --version
docker compose version
```

Для запуска без Docker используй Python 3.11, как в Dockerfile. В Docker-сценарии Python внутри контейнера уже берется из `Dockerfile`.

## 2. Подготовь `.env`

Склонируй репозиторий и выполняй команды из его корня. В корне проекта должен быть файл `.env`. Минимальный локальный вариант:

```dotenv
DJANGO_SUPERUSER_USERNAME=admin
DJANGO_SUPERUSER_EMAIL=admin@example.com
DJANGO_SUPERUSER_PASSWORD=admin

POSTGRES_DB=putevka
POSTGRES_USER=putevka
POSTGRES_PASSWORD=putevka
POSTGRES_PORT=5433

SECRET_KEY=local-dev-insecure-secret-key
DEBUG=true
ALLOWED_HOSTS=localhost,127.0.0.1,0.0.0.0
CSRF_TRUSTED_ORIGINS=http://localhost,http://127.0.0.1
BASE_URL=http://127.0.0.1:8000

TG_TOKEN_ADMIN=
TG_TOKEN_USERS=
TELEGRAM_STAFF_CHAT_IDS={}
TELEGRAM_LOG_CHAT_ID=
TG_BOT_USERS_USERNAME=

YC_EMAIL_USER=
YC_EMAIL_PASSWORD=
DEFAULT_FROM_EMAIL=test@example.com
CONTACT_EMAIL=talents@putevka-v-zhizn.ru

YANDEX_DISK_OAUTH_TOKEN=
YANDEX_DISK_VIDEO_FOLDER=Putevka/VideoBusinessCards
YANDEX_DISK_DOCUMENTS_FOLDER=Админка/документы
YANDEX_DISK_TIMEOUT_SECONDS=60
YANDEX_DISK_UPLOAD_TIMEOUT_SECONDS=900

TELEGRAM_SERVICE_TOKEN=local-telegram-token
AI_SERVICE_TOKEN=local-ai-token
AI_FILE_TOKEN_MAX_AGE=3600

PUBLIC_KEY_CALL=
CAMPAIGN_ID=
ZVONOK_API_INITIATE_URL=
ZVONOK_API_POLLING_URL=

DOZZLE_PORT=8080
DOZZLE_LEVEL=info
```

Для локальной разработки токены Telegram, Yandex Disk, звонков и AI можно оставить пустыми, если ты не проверяешь соответствующие интеграции.

## 3. Запуск через Docker Compose

Из корня репозитория:

```powershell
docker compose up -d --build
```

Что произойдет:

- соберется web-образ из `Dockerfile`;
- поднимется PostgreSQL `15`;
- web-контейнер дождется базу;
- выполнятся `makemigrations`, `migrate`, `collectstatic`;
- создастся superuser из переменных `DJANGO_SUPERUSER_*`;
- запустится Gunicorn с Django на `0.0.0.0:8000` в контейнере; порт опубликован только на `127.0.0.1:8000` хоста.

Чтобы запустить воркер уведомлений, добавь `RUN_BACKGROUND_WORKERS=true` в `.env`. AI и Telegram запускаются отдельно по инструкциям [AI-сервиса](ai-service.md) и [Telegram-сервиса](telegram-service.md).

Проверь контейнеры:

```powershell
docker compose ps
```

Открой сайт:

```text
http://127.0.0.1:8000
```

Админка:

```text
http://127.0.0.1:8000/admin/
```

Логин и пароль из минимального `.env`:

```text
admin / admin
```

### Автоматическая перезагрузка при разработке

```powershell
docker compose -f docker-compose.yml -f docker-compose.reload.yml up -d --build
```

При сохранении загруженного Python-модуля Django перезапускает веб-процесс. Правки шаблонов и CSS видны после обновления страницы. Изменения в логах, пользовательских загрузках и собранной статике перезагрузку не вызывают.

Чтобы отправлять уведомления в режиме автоперезагрузки, задай `RUN_BACKGROUND_WORKERS=true` в `.env` и заново запусти команду выше. Для отправки писем нужна настроенная почта. Для доставки в Telegram нужны настроенный бот и привязанный Telegram участника. Обработчик также отправит уведомления, которые уже ожидают отправки в локальной базе.

После изменения `requirements.txt` или `Dockerfile` пересобери только `web`. PostgreSQL продолжит работать.

```powershell
docker compose -f docker-compose.yml -f docker-compose.reload.yml up -d --build --no-deps web
```

В обычном режиме с Gunicorn используй `docker compose up -d --build --no-deps web`. В production и QA обработчик уведомлений включён по умолчанию. Production запускает Gunicorn с исходниками из образа и монтирует каталоги данных, логов и собранной статики.

### Симуляция звонка при регистрации

Чтобы проверить подтверждение телефона в локальном Docker без реального звонка, добавь `LOCAL_PHONE_CALL_SIMULATION=true` в `.env` и заново запусти Compose с `docker-compose.reload.yml`. После ввода номера на экране ожидания нажми **«Сымитировать ответ на звонок»**. Django подтвердит номер и завершит регистрацию штатным способом.

По умолчанию симуляция выключена. При `DEBUG=false` она недоступна.

### Тестовая почта Mailpit

Конфигурация `docker-compose.reload.yml` запускает Mailpit и направляет туда почту Django. На шаге подтверждения email нажми **«Открыть тестовую почту»**, открой письмо и перейди по ссылке подтверждения. Ящик доступен по адресу [http://127.0.0.1:8025](http://127.0.0.1:8025). Чтобы сменить порт, задай `MAILPIT_WEB_PORT` в `.env`.

Для локального запуска без автоперезагрузки можно включить Mailpit через `.env`:

```dotenv
DEBUG=true
MAILPIT_ENABLED=true
MAILPIT_INBOX_URL=http://127.0.0.1:8025
BASE_URL=http://127.0.0.1:8000
```

`MAILPIT_ENABLED=true` разрешает использовать Mailpit. `MAILPIT_INBOX_URL` задаёт адрес кнопки, а Django отправляет письма через SMTP `mailpit:1025`. `BASE_URL` указывает адрес приложения в ссылках из писем. Чтобы запустить Mailpit в той же сети и применить настройки к обычному `web`, выполни:

```powershell
docker compose -f docker-compose.yml -f docker-compose.reload.yml up -d --no-deps mailpit
docker compose up -d web
```

Для Mailpit нужны одновременно `DEBUG=true`, `MAILPIT_ENABLED=true` и непустая `MAILPIT_INBOX_URL`. В остальных случаях Django использует Postbox.

## 4. Логи и диагностика

Логи web-контейнера:

```powershell
docker compose logs -f web
```

Логи базы:

```powershell
docker compose logs -f db
```

Dozzle (ui для отображения логов) доступен локально:

```text
http://127.0.0.1:8080
```

Если порт занят, поменяй `DOZZLE_PORT` в `.env`, например:

```dotenv
DOZZLE_PORT=8081
```

## 5. Миграции и Django-команды внутри контейнера

Применить миграции вручную:

```powershell
docker compose exec web python manage.py migrate
```

Создать superuser вручную:

```powershell
docker compose exec web python manage.py createsuperuser
```

Открыть Django shell:

```powershell
docker compose exec web python manage.py shell
```

Запустить проверку проекта:

```powershell
docker compose exec web python manage.py check
```

## 6. Тестовые пользователи для staff-сценариев

Чтобы создать заполненных кандидатов и staff-пользователя:

```powershell
.\scripts\seed_container_db.ps1 -Count 5 -Staff
```

Или напрямую:

```powershell
docker compose exec web python manage.py seed_interview_users --count 5 --staff
```

Команда обновляет существующих seed-пользователей и не плодит дубли. Пароль по умолчанию:

```text
seed12345
```

Полезные параметры:

- `--count 10` — сколько кандидатов создать или обновить.
- `--prefix demo` — префикс username и email.
- `--password pass12345` — пароль seed-пользователей.
- `--staff` — создать или обновить staff-пользователя `seed_interviewer`.

## 7. Остановка и очистка

Остановить контейнеры:

```powershell
docker compose stop
```

Остановить и удалить контейнеры:

```powershell
docker compose down
```

Полностью удалить локальную PostgreSQL-базу проекта:

```powershell
docker compose down -v
```

`down -v` удаляет volume `postgres_data`, поэтому все локальные данные в Docker-базе пропадут.

## 8. Запуск без Docker

Этот режим удобен, если нужно быстро поднять только Django-сайт на SQLite.

Проверь виртуальное окружение:

```powershell
Test-Path .\.venv\Scripts\python.exe
```

Если окружения нет, создай его:

```powershell
python -m venv .venv
```

Установи зависимости:

```powershell
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Корневой `requirements.txt` содержит зависимости Django. Образ AI устанавливает `ai_service/requirements.txt`, образ Telegram — `telegram_service/requirements.txt`. Для полного набора тестов установи `requirements-ci.txt`. Он включает зависимости всех сервисов и `coverage`.

Подготовь `.env` по [примеру выше](#2-env). Если `DATABASE_URL` не задан, Django использует `db.sqlite3` в корне репозитория.

Проверь проект:

```powershell
.\.venv\Scripts\python.exe manage.py check
```

Примени миграции:

```powershell
.\.venv\Scripts\python.exe manage.py migrate
```

Создай администратора для входа в `/admin/`:

```powershell
.\.venv\Scripts\python.exe manage.py createsuperuser
```

Запусти сервер:

```powershell
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
```

Открой:

```text
http://127.0.0.1:8000
```

## 9. Частые проблемы

### Порт `8000` занят

Запусти Django на другом порту:

```powershell
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8001
```

Для Docker поменяй проброс порта в `docker-compose.yml` или останови процесс, который уже использует `8000`.

### PostgreSQL порт `5433` занят

Поменяй порт в `.env`:

```dotenv
POSTGRES_PORT=5434
```

Затем перезапусти:

```powershell
docker compose up -d
```

### Ошибка с `.env`

Проверь, что файл лежит в корне репозитория и содержит `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `SECRET_KEY`.

### Не открывается админка

Проверь, что миграции прошли и superuser создан:

```powershell
docker compose logs web
docker compose exec web python manage.py createsuperuser
```

### Нужен чистый старт

Для Docker:

```powershell
docker compose down -v
docker compose up -d --build
```

Для SQLite:

```powershell
Remove-Item .\db.sqlite3
.\.venv\Scripts\python.exe manage.py migrate
```

## 10. Как понять, что все работает

Минимальный чеклист:

- `docker compose ps` показывает `web` и `db` в рабочем состоянии.
- `http://127.0.0.1:8000` открывает сайт.
- `http://127.0.0.1:8000/admin/` открывает админку.
- В админку можно зайти под `admin / admin`, если использовался минимальный `.env`.
- `docker compose logs web` не показывает бесконечный цикл ошибок.
