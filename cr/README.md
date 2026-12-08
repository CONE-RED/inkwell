# Inkwell — CONE RED

Наш форк [Open WebUI](https://github.com/open-webui/open-webui): чат с Claude для тех, кто пишет
(книги, статьи, сценарии), где чаты, заметки и база знаний хранятся у нас, а не на claude.ai.

**URL:** https://inkwell.apps.cone.red · **Сервер:** `deployer@46.225.180.227:/opt/platform/apps/inkwell`

Всё наше лежит в `cr/` и `.github/workflows/cr-*.yml`. Остальное — upstream, его не трогаем:
так обновления с upstream мерджатся без конфликтов.

## Как устроено

```
браузер ──HTTPS──> Traefik ──> inkwell-webui (Open WebUI, порт 8080, сеть proxy + internal)
                                     │  OpenAI-совместимый API, Bearer BRIDGE_API_KEY
                                     ▼
                               inkwell-bridge (internal; через proxy наружу только /claude-auth)
                                     │  `claude -p` без инструментов, MCP и сохранения сессий
                                     ▼
                               Claude (вход через /claude-auth, как в Claude Code)
```

| Путь | Что |
|---|---|
| `cr/docker-compose.yml` | сервисы, Traefik-лейблы, настройки Open WebUI |
| `cr/webui/` | официальный образ Open WebUI (версия закреплена) + наши UI-дефолты (`static/loader.js`: крупнее текст, открытый сайдбар) |
| `cr/bridge/` | мост OpenAI API → Claude Code CLI |
| `cr/scripts/init-env.sh` | создаёт `cr/.env` со случайными секретами |
| `cr/scripts/backup.sh` | бэкап БД и файлов в `~/backups/inkwell` (хранит 14 последних) |

## CI/CD

- **`cr-deploy.yml`** — на push в `main` (изменения в `cr/`): валидация compose → сборка → smoke-тест моста →
  Trivy (мост блокирующий, образ upstream только отчёт) → на сервере: git sync → бэкап → `compose up` →
  ожидание healthcheck → проверки (публичный `/health`, регистрация закрыта, webui видит мост, `/claude-auth` закрыт без админа, `/v1` моста не публичен).
  На PR выполняется только проверочная часть. При падении в Summary есть команды отката.
- **`cr-upstream-bump.yml`** — по понедельникам проверяет новый релиз Open WebUI; если есть, пушит ветку
  `cr/bump-open-webui-<версия>`, гоняет на ней проверки и открывает issue со ссылкой «создать PR»
  (орга запрещает Actions открывать PR сами). Перед merge прочитать release notes: миграции БД необратимы
  (бэкап делается автоматически).
- Upstream-воркфлоу форка отключены в Actions (`gh workflow list --all`).
- Секрет репозитория: `VPS_SSH_KEY`.

## Первый запуск на сервере (один раз)

```bash
ssh deployer@46.225.180.227
git clone --depth 1 https://github.com/CONE-RED/inkwell.git /opt/platform/apps/inkwell
cd /opt/platform/apps/inkwell
ADMIN_EMAIL=you@cone.red bash cr/scripts/init-env.sh
cd cr && docker compose up -d --build
```

Пароль админа: `grep WEBUI_ADMIN_PASSWORD /opt/platform/apps/inkwell/cr/.env`. Сменить после первого входа.

## Доступ к Claude

Как в CoVibeCode / Claude Code: обычный вход в аккаунт Claude, без токенов в `.env`.

1. Войти в Inkwell админом → открыть **https://inkwell.apps.cone.red/claude-auth/**.
2. «Подключить Claude» → откроется claude.ai → разрешить → скопировать код → вставить → «Готово».

Мост запускает `claude auth login` и передаёт ему код; учётка лежит в volume `inkwell_claude-sessions`
(`CLAUDE_CONFIG_DIR`), переживает рестарты и обновляется самим CLI. Если вход слетел, чат пишет ссылку на эту страницу.
Страница доступна только админам Inkwell (мост проверяет сессию через Open WebUI), POST — только с нашего origin.

Необязательно: `CLAUDE_CODE_OAUTH_TOKEN` (`claude setup-token`) или `ANTHROPIC_API_KEY` в `cr/.env` перекрывают вход
(для команды на API-ключе). После правки `.env`: `cd cr && docker compose up -d bridge`.

## Важно

- Регистрация закрыта: пользователей добавляет админ в **Админ → Пользователи**.
- Админы не читают чужие чаты (`ENABLE_ADMIN_CHAT_ACCESS=False`).
- Большинство настроек Open WebUI применяются только при **первом** старте, дальше живут в БД.
  Менять в админке или разово выставить `RESET_CONFIG_ON_START=true`.
- Репозиторий **публичный** (так GitHub делает форки публичных репо): никаких секретов в git.
- Брендинг Open WebUI (логотип, название) не убираем: см. https://docs.openwebui.com/license.
- Мост работает как CoVibeCode: настоящие сессии Claude Code (`--input-format stream-json`, `--resume --fork-session`),
  поэтому история чата читается из кэша промптов, а не переписывается каждый ход; картинки и PDF доходят до Claude.
  Перегенерация / правка последнего сообщения / ветки чата форкают сессию с нужной точки. Если сессию не найти
  (старый чат, правка ранней истории) — один ход идёт «пересказом», дальше снова кэш. Сессии лежат в volume
  `inkwell_claude-sessions`, неиспользуемые дольше `BRIDGE_SESSION_TTL_DAYS` (30) удаляются. В логах моста
  (`docker logs inkwell-bridge`) на каждый ход видно `mode=resume|replay|new` и `cache_read`.
