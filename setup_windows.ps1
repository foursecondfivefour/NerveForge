#Requires -Version 5.1
<#
.SYNOPSIS
    Запуск NerveForge на Windows: проверка Python, выбор туннеля, рабочая папка.

.DESCRIPTION
    Скрипт ничего не делает молча. Каждый шаг либо сообщает, что нашёл, либо
    спрашивает подтверждение, либо называет причину, по которой дальше нельзя.

    Установка программ — только по явному согласию: без -InstallMissing скрипт
    ничего не ставит, а показывает список пакетов и ждёт ответа.

.PARAMETER InstallMissing
    Разрешить установку Python через winget, если его нет.

.PARAMETER InstallTunnel
    Разрешить установку клиента туннеля через winget, если не найден ни один.
    Без этого флага скрипт предложит варианты и остановится.

.PARAMETER TunnelMode
    auto (по умолчанию), cloudflared, tailscale или none.

.PARAMETER NoStart
    Только подготовить окружение, не запускать приёмник.

.EXAMPLE
    .\setup_windows.ps1
    Обычный первый запуск: проверки, вопросы, запуск.

.EXAMPLE
    .\setup_windows.ps1 -InstallTunnel -TunnelMode cloudflared
    Согласие на установку cloudflared и запуск через Cloudflare Quick Tunnel.
#>
[CmdletBinding()]
param(
    [switch]$InstallMissing,
    [switch]$InstallTunnel,
    [ValidateSet('auto', 'cloudflared', 'tailscale', 'none')]
    [string]$TunnelMode = 'auto',
    [switch]$NoStart
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$script:Warnings = 0
$script:ExitCode = 0

# ---------------------------------------------------------------- вывод
function Write-Step([string]$Text) {
    Write-Host ''
    Write-Host "== $Text" -ForegroundColor Cyan
}
function Write-Ok([string]$Text) { Write-Host "   [ok] $Text" -ForegroundColor Green }
function Write-Note([string]$Text) { Write-Host "   $Text" }
function Write-Problem([string]$Text) {
    Write-Host "   [!] $Text" -ForegroundColor Yellow
    $script:Warnings++
}
function Write-Fail([string]$Text) { Write-Host "   [x] $Text" -ForegroundColor Red }

function Read-YesNo([string]$Question, [bool]$Default = $true) {
    $hint = if ($Default) { '[Y/n]' } else { '[y/N]' }
    $answer = Read-Host "$Question $hint"
    if (-not $answer) { return $Default }
    return $answer -in @('Y', 'y', 'YES', 'yes', 'Д', 'д', 'ДА', 'да')
}

function Confirm-Phrase([string]$Prompt) {
    $answer = Read-Host $Prompt
    return $answer -ceq 'RUN AS ADMIN'
}

# ------------------------------------------------------------ окружение
function Test-IsAdmin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-PythonLauncher {
    <# Возвращает @{ Exe; Prefix; Version } или $null. #>
    $candidates = @()
    $python = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($python) { $candidates += @{ Exe = $python.Source; Prefix = @() } }
    $py = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($py) { $candidates += @{ Exe = $py.Source; Prefix = @('-3') } }

    foreach ($candidate in $candidates) {
        # chr(46) вместо '.' — кавычки вокруг аргумента ломаются в native-вызовах.
        $version = & $candidate.Exe @($candidate.Prefix) -c 'import sys; print(str(sys.version_info.major)+chr(46)+str(sys.version_info.minor))' 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $version) { continue }
        $parts = $version.Trim().Split('.')
        if ([int]$parts[0] -lt 3) { continue }
        if ([int]$parts[0] -eq 3 -and [int]$parts[1] -lt 10) { continue }
        return @{ Exe = $candidate.Exe; Prefix = $candidate.Prefix; Version = $version.Trim() }
    }
    return $null
}

function Get-TunnelBinary([string]$Name) {
    return Get-Command "$Name.exe" -ErrorAction SilentlyContinue
}

function Install-WingetPackage([string]$Id, [string]$What) {
    $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
    if (-not $winget) {
        Write-Fail "winget.exe не найден — установите $What вручную."
        return $false
    }
    $answer = Read-Host "Установить $What из winget (пакет $Id)? Введите Y для подтверждения"
    if ($answer -notin @('Y', 'y', 'YES', 'yes', 'Д', 'д', 'ДА', 'да')) {
        Write-Note 'Установка отменена; скрипт продолжит без неё.'
        return $false
    }
    & $winget.Source install --id $Id --exact --scope user `
        --accept-package-agreements --accept-source-agreements
    if ($LASTEXITCODE -ne 0) {
        Write-Fail "winget завершился с кодом $LASTEXITCODE при установке $What."
        return $false
    }
    Write-Ok "$What установлен."
    return $true
}

# --------------------------------------------------------------- шаги
function Step-AdminNotice {
    if (Test-IsAdmin) {
        Write-Step 'Права администратора'
        Write-Warning 'Передатчик и удалённые команды будут работать с правами администратора: команды через туннель смогут менять системные настройки и файлы других пользователей.'
        if (-not (Confirm-Phrase 'Для продолжения введите RUN AS ADMIN')) {
            throw 'Запуск с правами администратора отменён.'
        }
    }
}

function Step-Python {
    Write-Step 'Python'
    $launcher = Get-PythonLauncher
    if ($launcher) {
        Write-Ok "Python $($launcher.Version) — $($launcher.Exe)"
        return $launcher
    }

    Write-Problem 'Python 3.10+ не найден.'
    if (-not $InstallMissing) {
        Write-Note 'Варианты:'
        Write-Note '  1) Установить Python 3.12 с python.org и запустить скрипт снова.'
        Write-Note '  2) Запустить с -InstallMissing — скрипт предложит winget-пакет.'
        $script:ExitCode = 2
        return $null
    }
    if (Install-WingetPackage 'Python.Python.3.12' 'Python 3.12') {
        Write-Note 'Закройте и откройте PowerShell заново, затем повторите setup_windows.ps1.'
        $script:ExitCode = 0
        return $null
    }
    $script:ExitCode = 2
    return $null
}

function Step-Tunnel {
    Write-Step 'Туннель'
    $cloudflared = Get-TunnelBinary 'cloudflared'
    $tailscale = Get-TunnelBinary 'tailscale'

    if ($cloudflared) { Write-Ok "cloudflared: $($cloudflared.Source)" }
    if ($tailscale) { Write-Ok "tailscale: $($tailscale.Source)" }

    switch ($TunnelMode) {
        'none' {
            Write-Note 'Выбран локальный режим: публичного адреса не будет.'
            return 'none'
        }
        'cloudflared' {
            if ($cloudflared) { return 'cloudflared' }
            Write-Problem 'cloudflared не установлен.'
            if ($InstallTunnel -and (Install-WingetPackage 'Cloudflare.cloudflared' 'cloudflared')) {
                return 'cloudflared'
            }
            Write-Note 'Установите cloudflared вручную или запустите с -InstallTunnel.'
            $script:ExitCode = 2
            return $null
        }
        'tailscale' {
            if ($tailscale) { return 'tailscale' }
            Write-Problem 'tailscale не установлен.'
            if ($InstallTunnel -and (Install-WingetPackage 'Tailscale.Tailscale' 'Tailscale')) {
                return 'tailscale'
            }
            Write-Note 'Установите Tailscale вручную или запустите с -InstallTunnel.'
            $script:ExitCode = 2
            return $null
        }
    }

    if ($cloudflared) {
        Write-Note 'Будет использован Cloudflare Quick Tunnel: аккаунт не нужен, адрес меняется при каждом запуске.'
        return 'cloudflared'
    }
    if ($tailscale) {
        Write-Note 'cloudflared не найден — будет использован Tailscale Funnel (нужен вход в Tailscale).'
        return 'tailscale'
    }

    Write-Problem 'Ни cloudflared, ни tailscale не найдены: панель будет доступна только локально.'
    Write-Note 'Это рабочий режим — команды и файлы доступны с этой машины.'
    Write-Note 'Для публичного доступа: -InstallTunnel (winget) или cloudflare.com/cloudflare-one/connections/connect-networks/downloads/'
    if ($InstallTunnel) {
        $choice = 'Cloudflare.cloudflared'
        if (Read-YesNo 'Установить Tailscale вместо cloudflared?' $false) { $choice = 'Tailscale.Tailscale' }
        $what = if ($choice -eq 'Cloudflare.cloudflared') { 'cloudflared' } else { 'Tailscale' }
        if (Install-WingetPackage $choice $what) { return 'auto' }
    }
    return 'none'
}

function Step-Workspace {
    Write-Step 'Рабочая папка'
    $current = [Environment]::GetEnvironmentVariable('NERVEFORGE_WORKSPACE', 'User')
    if (-not $current) {
        $current = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'NerveForgeProjects'
    }
    Write-Note "Сейчас: $current"
    Write-Note 'Агент работает только внутри этой папки. Укажите свой проект, если нужно.'

    $input = Read-Host 'Путь (Enter — оставить как есть)'
    if ($input.Trim()) {
        $current = [Environment]::ExpandEnvironmentVariables($input.Trim().Trim('"'))
    }
    if (-not [IO.Path]::IsPathRooted($current)) {
        Write-Fail "Нужен абсолютный путь, получено: $current"
        $script:ExitCode = 2
        return $null
    }
    if (-not (Test-Path -LiteralPath $current -PathType Container)) {
        if (-not (Read-YesNo "Папки нет. Создать '$current'?" $true)) {
            Write-Fail 'Рабочая папка не выбрана; запуск остановлен.'
            $script:ExitCode = 2
            return $null
        }
        New-Item -ItemType Directory -Path $current -Force | Out-Null
    }
    $resolved = (Resolve-Path -LiteralPath $current).Path
    [Environment]::SetEnvironmentVariable('NERVEFORGE_WORKSPACE', $resolved, 'User')
    $env:NERVEFORGE_WORKSPACE = $resolved
    Write-Ok "Рабочая папка: $resolved"
    return $resolved
}

function Step-Summary([string]$PythonVersion, [string]$Tunnel, [string]$Workspace) {
    Write-Step 'Итог'
    Write-Note "NerveForge:   $Root"
    Write-Note "Python:       $PythonVersion"
    Write-Note "Туннель:      $Tunnel"
    Write-Note "Рабочая папка: $Workspace"
    Write-Note 'Токен и адрес панели появятся в баннере после запуска. Тем же токеном'
    Write-Note 'вводится кодовая фраза полного доступа — она печатается в баннере.'
}

# ----------------------------------------------------------------- main
try {
    Step-AdminNotice

    $python = Step-Python
    if (-not $python) { exit $script:ExitCode }

    $tunnel = Step-Tunnel
    if ($null -eq $tunnel) { exit $script:ExitCode }

    $workspace = Step-Workspace
    if (-not $workspace) { exit $script:ExitCode }

    Step-Summary $python.Version $tunnel $workspace

    if ($NoStart) {
        Write-Note 'Флаг -NoStart: окружение подготовлено, запуск пропущен.'
        exit 0
    }
    if (-not (Read-YesNo 'Запустить приёмник и туннель сейчас?' $true)) {
        Write-Note 'Запуск пропущен. Повторный запуск: .\setup_windows.ps1'
        exit 0
    }

    $runArgs = @((Join-Path $Root 'run.py'))
    if ($TunnelMode -ne 'auto') { $runArgs += @('--tunnel', $TunnelMode) }
    Push-Location $Root
    try {
        & $python.Exe @($python.Prefix) @runArgs
    }
    finally {
        Pop-Location
    }
}
catch {
    Write-Fail $_.Exception.Message
    exit 1
}
