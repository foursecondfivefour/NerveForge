# Развёртывание NerveForge

[English](../DEPLOY.md) · **Русский**

Два поддерживаемых способа запустить мост не на ноутбуке: контейнер и
Ansible-роль. Оба намеренно тонкие — NerveForge это Python на стандартной
библиотеке, компилировать нечего и service mesh настраивать не нужно.

Сначала прочитайте [SECURITY.md](SECURITY.md). Оба варианта ниже могут дать
машину в интернете, которая выполняет любую команду для любого, у кого есть один
токен. Это и есть продукт; решайте осознанно, хотите ли вы его выставлять.

---

## Контейнер

```bash
docker build -f docker/Dockerfile -t nerveforge .
docker run --rm -it -p 8766:8766 -v nf-data:/data nerveforge
```

Или через compose-файл, который к тому же публикует loopback-слушатель только на
`127.0.0.1`:

```bash
docker compose -f docker/docker-compose.yml up -d
docker compose -f docker/docker-compose.yml logs -f
```

### Что это за образ

| Свойство | Значение |
|---|---|
| База | `python:3.12-slim` |
| Зависимости в рантайме | никаких сверх интерпретатора |
| `cloudflared` | ставится при сборке (меняется через `--build-arg CLOUDFLARED_VERSION=…`) |
| Пользователь | `nerveforge` (uid 10001), не root |
| Порты | `8766` панель и API; `8767` (bootstrap) остаётся внутри контейнера |
| Туннель по умолчанию | `none` |

### Как посмотреть собранный образ

Образ поддаётся аудиту без запуска:

```bash
docker inspect nerveforge --format '{{json .Config.Labels}}' | python -m json.tool
docker inspect nerveforge --format '{{json .Config.Healthcheck.Test}}'
```

| Лейбл | Что означает |
|---|---|
| `org.opencontainers.image.version` | версия NerveForge в образе |
| `org.opencontainers.image.revision` | коммит, из которого собрано |
| `org.opencontainers.image.created` | время сборки, RFC 3339 |
| `org.opencontainers.image.licenses` | `MIT` |
| `com.github.foursecondfivefour.nerveforge.tunnel-default` | `none` |

Проставляются при сборке: `--build-arg NERVEFORGE_VERSION=$(cat VERSION)
--build-arg NERVEFORGE_REVISION=$(git rev-parse HEAD)
--build-arg NERVEFORGE_CREATED=$(date -u +%Y-%m-%dT%H:%M:%SZ)`. Если не передать,
лейблы скажут `unknown` — и средство аудита, которое верит лейблу, поверит и этому.

### Что здесь значит «здоров»

Healthcheck читает `ok` из `/api/health`, а не код ответа. `ok` равен false, если
не выполнено любое из четырёх условий:

| Проверка | Падает, когда |
|---|---|
| `panel` | `static/index.html` нет рядом с пакетом |
| `data_dir` | каталога данных не существует |
| `data_writable` | процесс не может в него писать |
| `token_loaded` | токен не был прочитан при старте |

Проба, которая проверяла только доступность, проходила на мосте вообще без
панели — так пустая страница могла выглядеть здоровой. Тело ответа публичное:
булевы признаки и имена файлов, никогда учётные данные.

### Решения, о которых стоит знать

**Туннель выключен по умолчанию.** Контейнер, который открывает публичный
туннель сразу при старте, — это сюрприз, а на конце у него shell. Включайте
явно:

```bash
docker run --rm -it -p 8766:8766 -v nf-data:/data \
  -e NERVEFORGE_TUNNEL=cloudflared nerveforge
```

**`/data` должен быть томом.** Там токен, журнал аудита, бэкапы скиллов и
журнал MCP. Без тома каждый `docker run` выпускает новый токен и выбрасывает
историю — иногда это ровно то, что нужно, но никогда не хорошее значение по
умолчанию. Токен и фраза лежат в `/data/config` (`NERVEFORGE_CONFIG_DIR`).
Именованный том получает владельца из образа; каталог хоста или `--tmpfs`
должны быть доступны на запись uid 10001 (`chown 10001:10001 DIR` или
`--tmpfs /data:uid=10001,gid=10001`), иначе мост не запустится.

**`/workspace` — где работает агент.** Смонтируйте туда проект. Он writable
намеренно: мост, который не может писать файлы, — это API только для чтения.

**Порт 8767 остаётся внутри контейнера.** Этот слушатель отдаёт токен и кодовую
фразу после проверки `Origin` и слушает loopback самого контейнера, до которого
не доходит ни один проброс `-p`; compose его не публикует. Проверка `Origin`
останавливает браузеры, а не другие процессы, поэтому защита — именно привязка
к loopback, и её стоит сохранить. В контейнере берите токен из баннера
(`docker compose logs nerveforge`) или `docker compose exec nerveforge cat
/data/config/token` и вставляйте его в панели в разделе «Настройки».

**Исходящий доступ — это и есть смысл.** Контейнеру нужен интернет для туннелей,
GitHub (скиллы, каталог инструментов) и Context7 (справка по библиотекам). Если
закрыть egress, эти функции деградируют молча: скиллы показывают `unknown`, а
справка не находится.

---

## Ansible

```bash
cd ansible
cp inventory.example.ini inventory.ini   # поправьте ansible_host и ansible_user
ansible-playbook -i inventory.ini site.yml
```

Роль имеет две формы:

| `nf_install_mode` | Что происходит |
|---|---|
| `source` (по умолчанию) | клонирует репозиторий на `nf_version`, ставит в virtualenv, пишет укреплённый systemd-unit |
| `image` | копирует `docker/docker-compose.yml` и запускает стек через `docker compose` |

### Что она делает

- системного пользователя `nerveforge` с `/usr/sbin/nologin`;
- `/var/lib/nerveforge` (0750) для данных, `/srv/nerveforge/workspace` для файлов;
- `/etc/nerveforge.env` и systemd-unit с `NoNewPrivileges`,
  `ProtectSystem=strict`, `ProtectHome=read-only`, пустым набором capability и
  фильтром системных вызовов `@system-service`;
- `cloudflared` в `/usr/local/bin`, когда `nf_tunnel` равен `cloudflared` или `auto`.

### Чего она намеренно не делает

**Она никогда не включает полный доступ.** Включение — это решение времени
работы, принимаемое в панели с кодовой фразой. Инструмент провижининга, который
оставляет shell включённым после каждой перезагрузки, — это другой продукт.

**Она никогда не хранит токен.** Мост сам выпускает его при первом запуске и
держит в каталоге данных, поэтому токен никогда не становится переменной в
inventory, vault или журнале.

### Переменные, которые вы действительно будете менять

```yaml
nf_version: "v8.12.0"      # тег (с префиксом v), ветка или коммит
nf_tunnel: none            # none | cloudflared | tailscale | auto
nf_workspace: /srv/nerveforge/workspace
nf_public_upload_extra: "" # например ".txt,.log", чтобы расширить дроп-бокс
```

Полный список: `ansible/roles/nerveforge/defaults/main.yml`.

### Проверка результата

```bash
systemctl status nerveforge
journalctl -u nerveforge -n 30       # баннер печатает токен и порт панели
curl -s http://127.0.0.1:8766/api/health
```

Эндпоинту здоровья токен не нужен, он отвечает `{"ok": true, "service":
"nerveforge"}`. Сам токен — в журнале, один раз, при запуске.

---

## Что выбрать

| Хотите | Берите |
|---|---|
| Быстро посмотреть или одноразовый экземпляр | `docker run` |
| Чтобы агент работал с одним каталогом проекта | compose, с примонтированным `/workspace` |
| Долгоживущий хост с нормальным unit и журналом | Ansible, режим `source` |
| Использовать уже имеющийся Docker-хост | Ansible, режим `image` |

Ни один вариант не открывает туннель по умолчанию. Это решение за вами, и
именно о нём стоит подумать.
