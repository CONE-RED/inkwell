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
                               Claude — у каждого пользователя СВОЙ аккаунт (вход на /claude-auth, как в Claude Code)
```

| Путь | Что |
|---|---|
| `cr/docker-compose.yml` | сервисы, Traefik-лейблы, настройки Open WebUI |
| `cr/webui/` | официальный образ Open WebUI (версия закреплена) + наше: `static/loader.js` (крупнее текст, открытый сайдбар, плашка «подключите Claude», мета для iPhone), иконки и PWA-манифест |
| `cr/bridge/` | мост OpenAI API → Claude Code CLI |
| `cr/scripts/init-env.sh` | создаёт `cr/.env` со случайными секретами |
| `cr/scripts/prune-claude-accounts.sh` | удаляет вход в Claude у удалённых пользователей (cron) |
| `cr/scripts/backup.sh` | бэкап БД и файлов в `~/backups/inkwell` (хранит 14 последних) |

## CI/CD

- **`cr-deploy.yml`** — на push в `main` (изменения в `cr/`): валидация compose → сборка → smoke-тест моста →
  Trivy (мост блокирующий, образ upstream только отчёт) → на сервере: git sync → бэкап → `compose up` →
  ожидание healthcheck → проверки (публичный `/health`, регистрация закрыта, webui видит мост, `/claude-auth` закрыт без входа, `/v1` моста не публичен).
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

У каждого пользователя **свой** аккаунт Claude, общего нет. Вход тот же, что в Claude Code / CoVibeCode.

1. Пользователь входит в Inkwell. Пока Claude не подключён, сверху висит плашка «Подключите свой аккаунт Claude».
2. **https://inkwell.apps.cone.red/claude-auth/** → «Подключить Claude» → claude.ai → разрешить → код → «Готово».

После подключения страница показывает только «Готово». Сменить или отключить аккаунт: Настройки → Claude (или `/claude-auth/?manage=1`).

Как устроено: Open WebUI передаёт мосту id пользователя (`ENABLE_FORWARD_USER_INFO_HEADERS`), мост запускает
`claude` этого пользователя с его `CLAUDE_CONFIG_DIR` = `~/.claude/users/<id>` в volume `inkwell_claude-sessions`.
Учётки, сессии и кэш не смешиваются между людьми, переживают рестарты, токен обновляет сам CLI.
`/claude-auth` проверяет сессию Inkwell через Open WebUI (pending-пользователям нельзя), POST — только с нашего origin.
Общие `CLAUDE_CODE_OAUTH_TOKEN` / `ANTHROPIC_API_KEY` мост намеренно игнорирует.

Удалили пользователя в Inkwell → его вход в Claude стирается ночью (cron 04:17, `cr/scripts/prune-claude-accounts.sh`,
лог `~/logs/inkwell-prune.log`; ставится деплоем). Вручную: `bash cr/scripts/prune-claude-accounts.sh [--dry-run]`.

## С телефона (приложение)

Inkwell ставится как приложение (PWA), магазин не нужен:
- **iPhone:** Safari → inkwell.apps.cone.red → «Поделиться» → «На экран „Домой“».
- **Android:** Chrome → меню ⋮ → «Установить приложение» (или баннер внизу).

Иконка и название — `cr/webui/static/` (иконки генерит `cr/webui/make-icons.py`), манифест `inkwell-manifest.json`
подставляется через `EXTERNAL_PWA_MANIFEST_URL`. **Лицензия Open WebUI:** свой брендинг можно, пока у сервиса
≤ 50 пользователей за 30 дней; больше — вернуть «Open WebUI» в название/лого или брать enterprise-лицензию.

## Настройки (простой режим)

По умолчанию в настройках видно только нужное: **Claude**, тема / язык / масштаб, имя и пароль, архив чатов.
«Показать все настройки» внизу меню возвращает всё остальное (запоминается в браузере), поиск тоже ищет по всем.
Админские разделы не тронуты. Сделано поверх официального образа: `cr/webui/static/custom.css` (что скрыто) и
`loader.js` (раздел Claude). После обновления Open WebUI открыть настройки и проверить глазами.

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
