# setup_windows.ps1 — kept so that older instructions keep working.
#
# The installer is Python now, and it is the same program on every system:
# `.\nerveforge install`. This script finds a Python 3.10+ and hands over; it
# installs nothing itself, so there is one place where the steps live and one
# place to fix a step that breaks.
#
# New parameters do not belong here. Add them to `nerveforge install` instead,
# where Linux, macOS and Termux get them too.
#
# Usage:
#   .\setup_windows.ps1                  interactive, the same questions
#   .\setup_windows.ps1 --plan           show what would change
#   .\setup_windows.ps1 --tunnel none    pass any installer flag through
[CmdletBinding()]
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$InstallerArgs
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path

function Find-Python {
    $candidates = @('python', 'python3', 'py')
    foreach ($name in $candidates) {
        $exe = Get-Command $name -ErrorAction SilentlyContinue
        if (-not $exe) { continue }
        $probe = @(
            '-c',
            'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)'
        )
        # The Microsoft Store alias (WindowsApps\python.exe) and a `py` with no
        # interpreter behind it both write to stderr; with
        # $ErrorActionPreference = 'Stop', Windows PowerShell 5.1 turns that
        # into a terminating error, and the script died with a red stack trace
        # instead of the message below. A failed probe means "try the next one".
        try {
            $ErrorActionPreference = 'Continue'
            & $exe.Source @probe 2>$null
            if ($LASTEXITCODE -eq 0) { return $exe.Source }
        } catch {
            continue
        } finally {
            $ErrorActionPreference = 'Stop'
        }
    }
    return $null
}

$Python = Find-Python
if (-not $Python) {
    Write-Host "Python 3.10 or newer is required and was not found." -ForegroundColor Red
    Write-Host "Install it from https://www.python.org/downloads/ (tick 'Add to PATH')"
    Write-Host "or from the Microsoft Store, then run this script again."
    exit 2
}

Write-Host "Using $Python"
& $Python (Join-Path $Root 'nerveforge') install @InstallerArgs
exit $LASTEXITCODE
