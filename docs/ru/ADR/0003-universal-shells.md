# 0003. Оболочки — реестр типов, а не ветвление по имени

[English](../../ADR/0003-universal-shells.md) · **Русский**

**Статус:** принято (7.0.8, заменяет Unity-мост)

## Контекст

В проекте был отдельный мост под Unity (.cs/.shader), а список оболочек был
захардкожен ветками `if shell == "powershell" ... elif shell == "cmd"`. Любая
новая оболочка (zsh, fish, WSL) требовала правок в трёх местах, а на Android
(Termux) пути к бинарям вообще другие.

## Решение

- `platform_support.SHELL_REGISTRY` — данные, а не код: `id`, `label`, `kind`
  (`posix` | `powershell` | `cmd` | `wsl`).
- `uzhas_manager.build_argv` ветвится по **типу**, а не по имени; добавление
  оболочки — одна запись в реестре.
- Unity-мост удалён: `/api/public/assets` принимает расширения любого
  текстового артефакта (allowlist расширяется через
  `NERVEFORGE_PUBLIC_UPLOAD_EXTRA`), `/api/public/scripts` сохранён как
  legacy-маршрут для `.cs`.

## Последствия

- Один и тот же код работает на Linux, macOS, Windows (PowerShell/CMD/WSL) и
  Termux; тесты гоняют обе ветки через `is_windows()`.
- `wsl` вызывает `-e sh -lc`, а не конкатенацию строк — кавычки не ломаются.
