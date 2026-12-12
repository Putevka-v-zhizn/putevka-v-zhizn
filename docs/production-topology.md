---
title: "Топология production"
description: "Серверы, потоки данных и диагностика отказов production."
---

# Топология production

## Серверы

| Обозначение | Hostname | Роль и сервисы | Провайдер и регион | vCPU | Диски | Netdata |
| --- | --- | --- | --- | --- | --- | --- |
| Сервер приложения | `cv6065089.novalocal` | Сайт и данные. Nginx, Django, PostgreSQL, локальные медиа, выгрузка бэкапов, Dozzle, агент Netdata | **Требует уточнения**, Россия | 4 ГБ | ФС `/` 60 ГБ | [All Nodes][netdata-cloud] |
| Сервер воркеров | `ubuntu-2gb-hel1-1` | AI- и Telegram-воркеры, Dozzle, агент Netdata с внешними проверками сайта и TLS | **Требует уточнения**, Финляндия | 2 ГБ | ФС `/` 20 ГБ | [All Nodes][netdata-cloud] |

## Запросы, очереди и данные

<div role="region" aria-label="Схема серверов production" tabindex="0" style="overflow-x: auto" markdown="1">
<div style="min-width: 680px" markdown="1">

```mermaid
---
config:
  flowchart:
    nodeSpacing: 28
    rankSpacing: 38
    padding: 10
  themeVariables:
    fontSize: 20px
---
flowchart TD
    User["Пользователь"] --> Nginx
    subgraph App["Сервер приложения"]
        Nginx["Nginx"] --> Django["Django"]
        Django --> DB[("PostgreSQL")]
        Django --> Media[("Локальные медиа")]
        Backup["Таймеры бэкапов"]
        AppAgent["Агент Netdata"]
        AppLogs["Dozzle"]
    end
    subgraph Workers["Сервер воркеров"]
        AI["AI-воркер"]
        Telegram["Telegram-воркер"]
        WorkerAgent["Агент Netdata"]
        WorkerLogs["Dozzle"]
        Relay["Выход туннеля"]
    end
    AI -->|"API очереди"| Nginx
    Telegram -->|"API очереди"| Nginx
    Django -->|"Файлы пользователей"| Yandex["Яндекс Диск"]
    Backup -->|"Бэкапы PostgreSQL"| Yandex
    AppAgent -.->|"Туннель алертов"| Relay
    Relay -.-> Bot["Telegram Bot API"]
```

</div>
</div>

| Маршрут | Протокол и назначение |
| --- | --- |
| Пользователь → Nginx → Django → PostgreSQL | HTTPS до Nginx, HTTP до Django, PostgreSQL по TCP для данных, очередей и путей к файлам |
| AI- и Telegram-воркеры → Nginx → Django | HTTPS до внутреннего API через Nginx. Воркеры опрашивают очереди и передают результаты. Telegram-воркер также передаёт входящие события |
| AI-воркер → OpenAI API, Telegram-воркер → Telegram Bot API | HTTPS для AI-запросов, отправки сообщений и long polling |
| Django → Яндекс Диск | HTTPS для загрузки и чтения пользовательских файлов, включая документы и видеовизитки |
| Таймеры бэкапов → PostgreSQL → Яндекс Диск | `pg_dump` читает PostgreSQL. rclone выгружает зашифрованные части через WebDAV по HTTPS |
| Netdata приложения → выход туннеля на сервере воркеров → Telegram Bot API | Алерты проходят по туннелю до сервера воркеров и далее по HTTPS в Telegram Bot API для доставки в технический чат |

[AI-сервис](ai-service.md) · [Telegram-сервис][telegram-service] · [Резервные копии PostgreSQL](backups.md)

## Мониторинг и туннели

Оба агента собирают CPU, память, диски и состояние контейнеров. На сервере приложения также контролируются PostgreSQL, `/readyz`, HTTP-метрики, очереди и бэкапы.

| Откуда → куда | Доступ или проверка |
| --- | --- |
| Дежурный → Сервер приложения | SSH-проброс к Netdata приложения и Dozzle |
| Дежурный → Сервер воркеров | SSH-проброс к Netdata воркеров и Dozzle |
| Netdata воркеров → публичный Nginx | HTTPS-проверка `/healthz` и проверка срока TLS-сертификата |
| Netdata воркеров → Telegram Bot API | HTTPS для оповещений о проверках и состоянии хоста воркеров |

Для локального доступа к агентам Netdata пробрось их loopback-порт по SSH. Подставь SSH-адреса из закрытого инвентаря и запусти команды в отдельных терминалах.

```bash
ssh -N -L 19999:127.0.0.1:19999 "$production_ssh"
ssh -N -L 20000:127.0.0.1:19999 "$workers_ssh"
```

Параметры доступа к Dozzle и инструкции по доставке алертов приведены отдельно. [Логи production](production-logging.md) · [Инструкции Netdata и алертинга][observability]

## Влияние отказов

| Отказ | Что перестанет работать | С чего начать диагностику |
| --- | --- | --- |
| Nginx, Django или весь сервер приложения | Сайт и API очередей недоступны. При отказе всего хоста также пропадают БД, медиа, локальные панели и запуск бэкапов | Проверить внешний `/healthz` и TLS на сервере воркеров в [Netdata Cloud][netdata-cloud], затем Nginx и логи Django |
| PostgreSQL | Не работают операции с данными, выдача задач и запись результатов. Новые дампы не создаются. Публичный `/healthz` может вернуть `200` | Проверить локальный `/readyz`, контейнер БД, соединения, блокировки и диск на сервере приложения в [Netdata Cloud][netdata-cloud] |
| AI-воркер | Останавливается обработка AI-задач, включая транскрибацию. Задания ждут обработки в очереди | Проверить возраст очереди, активность воркера и его логи в Dozzle |
| Telegram-воркер | Останавливаются прикладные исходящие уведомления и приём событий бота. При отказе всего хоста воркеров пропадают оба воркера и внешние проверки сайта | Проверить доступность хоста, возраст очереди, опрос Django и ошибки Telegram Bot API |
| Туннель доставки алертов | Netdata сервера приложения продолжает оценивать правила локально. Его уведомления могут не дойти до технического чата | Сравнить локальные алерты с сообщениями в чате. Проверить туннель на сервере приложения и на сервере воркеров, затем проверить доступность Telegram Bot API с сервера воркеров |
| API Яндекс Диска | Загрузка и чтение пользовательских файлов могут завершаться ошибкой. AI-задачи, которым нужен такой файл, могут не обработаться | Проверить ошибки загрузки и скачивания в логах Django |
| Выгрузка на Яндекс Диск | Новые комплекты остаются в локальной очереди. При заполнении очереди создание новых копий прекращается | Проверить таймер загрузчика, возраст последней подтверждённой копии и свободное место. [Резервные копии PostgreSQL](backups.md) |

При изменении узла, сервиса или маршрута обнови эту страницу в том же PR или в связанном PR к документации. [Деплой](deployment.md)

[netdata-cloud]: https://app.netdata.cloud/spaces/putevka-v-zhizn/rooms/all-nodes/nodes
[observability]: https://github.com/Putevka-v-zhizn/putevka-observability
[telegram-service]: https://github.com/Putevka-v-zhizn/putevka-v-zhizn/blob/main/TELEGRAM_SERVICE.md
