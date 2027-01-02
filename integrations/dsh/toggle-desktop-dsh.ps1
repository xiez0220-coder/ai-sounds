# Enable or disable AI Sounds (清禾 · 本地语音) as the Read Aloud provider in Desktop DSH.
# Usage:
#   powershell -NoProfile -ExecutionPolicy Bypass -File ".\integrations\dsh\toggle-desktop-dsh.ps1" -Enable
#   powershell -NoProfile -ExecutionPolicy Bypass -File ".\integrations\dsh\toggle-desktop-dsh.ps1" -Disable
param(
    [switch]$Enable,
    [switch]$Disable
)
$ErrorActionPreference = 'Stop'
if ($Enable -eq $Disable) { throw 'Specify exactly one of -Enable or -Disable.' }

$repoDir    = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$runtimeDir = if ($env:AI_SOUNDS_RUNTIME) { $env:AI_SOUNDS_RUNTIME } else { 'D:\AI-Sounds-Runtime' }
$privateDir = if ($env:AI_SOUNDS_PRIVATE) { $env:AI_SOUNDS_PRIVATE } else { 'D:\AI-Sounds-Private' }
$runtimeDir = [IO.Path]::GetFullPath($runtimeDir)
$privateDir = [IO.Path]::GetFullPath($privateDir)
$profileDir = Join-Path $env:USERPROFILE '.dsh\profiles\desktop'
$patchPath  = Join-Path $profileDir 'cordis.patch.yml'
$backupPath = Join-Path $profileDir 'cordis.patch.yml.bak-before-ai-sounds'
$pluginDst  = Join-Path $profileDir 'ai-sounds-provider.mjs'
$configDst  = Join-Path $profileDir 'ai-sounds-desktop.json'
$pluginSrc  = Join-Path $PSScriptRoot 'desktop-provider.mjs'

if (-not (Test-Path -LiteralPath $patchPath)) {
    throw "Desktop DSH cordis.patch.yml not found: $patchPath"
}

$beginMark = '# --- ai-sounds-desktop-begin ---'
$endMark   = '# --- ai-sounds-desktop-end ---'

$raw = Get-Content -LiteralPath $patchPath -Raw -Encoding UTF8
# Strip any previous ai-sounds block cleanly
$pattern = "(?s)\r?\n?" + [regex]::Escape($beginMark) + ".*?" + [regex]::Escape($endMark) + "\r?\n?"
$cleaned = [regex]::Replace($raw, $pattern, "`r`n").TrimEnd()

if ($Disable) {
    [IO.File]::WriteAllText($patchPath, $cleaned + "`r`n", [Text.UTF8Encoding]::new($false))
    if (Test-Path -LiteralPath $pluginDst) { Remove-Item -LiteralPath $pluginDst -Force }
    if (Test-Path -LiteralPath $configDst) { Remove-Item -LiteralPath $configDst -Force }
    Write-Output 'Desktop DSH Read Aloud restored to default (deepseek-tts). Restart DSH to take effect.'
    exit 0
}

if (-not (Test-Path -LiteralPath $backupPath)) {
    Copy-Item -LiteralPath $patchPath -Destination $backupPath
}
Copy-Item -LiteralPath $pluginSrc -Destination $pluginDst -Force
$cfgJson = (@{ repo = $repoDir; runtime = $runtimeDir; private = $privateDir } | ConvertTo-Json)
[IO.File]::WriteAllText($configDst, $cfgJson + "`r`n", [Text.UTF8Encoding]::new($false))

$block = @"

$beginMark
- id: text-to-speech
  config:
    defaultProvider: ai-sounds
- insert:
    - id: ai-sounds-local-speech
      name: ./ai-sounds-provider.mjs
      inject:
        - textToSpeech
$endMark
"@

[IO.File]::WriteAllText($patchPath, $cleaned + "`r`n" + $block.TrimStart() + "`r`n", [Text.UTF8Encoding]::new($false))
Write-Output 'Desktop DSH Read Aloud switched to AI Sounds (清禾 · 本地语音). Restart Desktop DSH to take effect.'
