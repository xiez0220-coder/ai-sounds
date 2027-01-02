# Codex / CLI helper: pipe text in or pass -Text to speak aloud via AI Sounds (auto-starts Phase 1 gateway if offline).
# Example:
#   powershell -NoProfile -ExecutionPolicy Bypass -File ".\integrations\codex\speak.ps1" -Text "任务已完成"
param(
    [string]$Text = '',
    [switch]$NoPlay
)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$rt   = if ($env:AI_SOUNDS_RUNTIME) { $env:AI_SOUNDS_RUNTIME } else { 'D:\AI-Sounds-Runtime' }
$py   = Join-Path $rt 'env\speech\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $py)) { throw "Missing AI Sounds runtime python: $py" }

if (-not $Text) {
    $Text = [IO.StreamReader]::new([Console]::OpenStandardInput(), [Text.Encoding]::UTF8).ReadToEnd()
}
if (-not $Text.Trim()) { exit 0 }

$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
if ($repo.Contains([IO.Path]::PathSeparator)) { throw 'Repository path contains a search path separator.' }
$env:PYTHONPATH = $repo

# Auto-start Phase 1 gateway if not running
& $py -B -P -m aisounds.launch --phase 1 --reuse --no-browser | Out-Null
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$cliArgs = @('-B', '-P', '-m', 'aisounds', '--client', 'codex', 'speak', '--stdin', '--json')
if (-not $NoPlay) { $cliArgs += '--play' }
$OutputEncoding = [Text.UTF8Encoding]::new($false)
$Text | & $py @cliArgs
exit $LASTEXITCODE
