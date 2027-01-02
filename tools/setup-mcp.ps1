# One-click installer/uninstaller for AI Sounds local MCP server and global AGENTS.md rules.
# Usage:
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\setup-mcp.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\setup-mcp.ps1 -Target antigravity -DryRun
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\setup-mcp.ps1 -Target codex -SkipRules
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\setup-mcp.ps1 -Remove
[CmdletBinding()]
param(
    [ValidateSet('all', 'antigravity', 'codex')]
    [string[]]$Target = @('all'),
    [switch]$Remove,
    [switch]$SkipRules,
    [switch]$DryRun,
    [string]$UserHome = $env:USERPROFILE
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ([string]::IsNullOrWhiteSpace($UserHome)) {
    throw 'UserHome is empty. Pass -UserHome explicitly or ensure USERPROFILE is set.'
}

$rt = if ($env:AI_SOUNDS_RUNTIME) { $env:AI_SOUNDS_RUNTIME } else { 'D:\AI-Sounds-Runtime' }
$privateRoot = if ($env:AI_SOUNDS_PRIVATE) { $env:AI_SOUNDS_PRIVATE } else { 'D:\AI-Sounds-Private' }
$rt = [IO.Path]::GetFullPath($rt).TrimEnd([char]'\')
$privateRoot = [IO.Path]::GetFullPath($privateRoot).TrimEnd([char]'\')
$userHomeFull = [IO.Path]::GetFullPath($UserHome).TrimEnd([char]'\')
$py = Join-Path $rt 'env\speech\Scripts\python.exe'

if (-not (Test-Path -LiteralPath $py -PathType Leaf)) {
    throw "Isolated speech Python not found: $py`nRun .\tools\setup.ps1 first (or set `$env:AI_SOUNDS_RUNTIME to your runtime directory)."
}

$utf8NoBom = [Text.UTF8Encoding]::new($false)
$wantAntigravity = ($Target -contains 'all') -or ($Target -contains 'antigravity')
$wantCodex = ($Target -contains 'all') -or ($Target -contains 'codex')

function Read-TextFile([string]$Path) {
    return [IO.File]::ReadAllText($Path, [Text.UTF8Encoding]::new($false))
}

function Write-TextFile([string]$Path, [string]$Content, [string]$ActionLabel) {
    if ($DryRun) {
        Write-Output "[DryRun] $ActionLabel -> $Path"
        return
    }
    $dir = [IO.Path]::GetDirectoryName($Path)
    $null = [IO.Directory]::CreateDirectory($dir)
    $tmp = [IO.Path]::Combine($dir, [IO.Path]::GetRandomFileName())
    try {
        [IO.File]::WriteAllText($tmp, $Content, $utf8NoBom)
        if ([IO.File]::Exists($Path)) {
            if ([IO.File]::ReadAllText($Path) -ceq $Content) { return }
            $bak = "$Path.bak-before-ai-sounds"
            if (-not [IO.File]::Exists($bak)) { [IO.File]::Copy($Path, $bak) }
            $rollback = "$tmp.previous"
            [IO.File]::Replace($tmp, $Path, $rollback)
            [IO.File]::Delete($rollback)
        } else {
            [IO.File]::Move($tmp, $Path)
        }
    } finally {
        if ([IO.File]::Exists($tmp)) { [IO.File]::Delete($tmp) }
    }
    Write-Output "[OK] $ActionLabel -> $Path"
}

function Update-GlobalRules([string]$RulesPath, [string]$ClientLabel) {
    $beginMark = '<!-- ai-sounds-rules-begin -->'
    $endMark = '<!-- ai-sounds-rules-end -->'
    $blockPattern = '(?s)(?:\r?\n)*' + [regex]::Escape($beginMark) + '.*?' + [regex]::Escape($endMark) + '(?:\r?\n)*'

    $rulesBlock = @(
        $beginMark
        '# 本地语音朗读规则（AI Sounds）'
        ''
        '当用户要求「朗读」「念出来」「语音播报」「用清禾读」或停止朗读时，遵循以下规则：'
        ''
        '1. **优先调用本地 MCP 工具**：使用 `ai_sounds_speak` 进行本地语音合成与播放（默认使用「清禾」音色，网关未启动时会自动拉起，空闲 180 秒后自动释放显存）。'
        '2. **禁止擅自回退**：不要自行调用 Windows `System.Speech` / SAPI 机械音、PowerShell 语音或云端 TTS 替代；若 `ai_sounds_speak` 报错，直接告知用户错误原因。'
        '3. **停止朗读**：当用户说「停」「别念了」「停止朗读」时，立即调用 `ai_sounds_stop`。'
        '4. **朗读内容提炼**：送入 `ai_sounds_speak` 的文本保持口语化纯文本，跳过代码块、长链接与原始日志。'
        $endMark
    ) -join "`r`n"

    $exists = Test-Path -LiteralPath $RulesPath -PathType Leaf
    $raw = if ($exists) { Read-TextFile $RulesPath } else { '' }
    $hasMarked = [regex]::IsMatch($raw, $blockPattern)

    if ($Remove) {
        if (-not $exists) {
            Write-Output "[Skip] $ClientLabel global rules not found -> $RulesPath"
            return
        }
        if (-not $hasMarked) {
            Write-Output "[Skip] Managed AI Sounds rules block not found in $ClientLabel AGENTS.md -> $RulesPath"
            return
        }
        $cleaned = [regex]::Replace($raw, $blockPattern, "`r`n`r`n").Trim()
        $out = if ([string]::IsNullOrWhiteSpace($cleaned)) { '' } else { $cleaned + "`r`n" }
        Write-TextFile $RulesPath $out "Remove $ClientLabel global rules block"
        return
    }

    if ($hasMarked) {
        $exactPattern = '(?s)' + [regex]::Escape($beginMark) + '.*?' + [regex]::Escape($endMark)
        $updated = [regex]::Replace($raw, $exactPattern, [System.Text.RegularExpressions.MatchEvaluator]{ param($m) $rulesBlock })
        $out = $updated.TrimEnd() + "`r`n"
        Write-TextFile $RulesPath $out "Update $ClientLabel global rules block"
        return
    }

    if ($raw -match '(?m)^#\s*本地语音朗读规则（AI Sounds）\s*$') {
        Write-Output "[Warn] Unmanaged AI Sounds rules heading already exists in $RulesPath; skipping to avoid duplication."
        return
    }

    $trimmed = $raw.TrimEnd()
    $out = if ([string]::IsNullOrWhiteSpace($trimmed)) {
        $rulesBlock + "`r`n"
    } else {
        $trimmed + "`r`n`r`n" + $rulesBlock + "`r`n"
    }
    Write-TextFile $RulesPath $out "Install $ClientLabel global rules block"
}

$configArgs = @('-B', '-I', '-X', 'utf8', (Join-Path $PSScriptRoot 'mcp_config.py'),
    '--home', $userHomeFull, '--runtime', $rt, '--private', $privateRoot)
if ($wantAntigravity) { $configArgs += '--antigravity' }
if ($wantCodex) { $configArgs += '--codex' }
if ($Remove) { $configArgs += '--remove' }
if ($DryRun) { $configArgs += '--dry-run' }
& $py @configArgs
if ($LASTEXITCODE -ne 0) { throw 'MCP configuration update failed. Check ownership markers and file syntax.' }

if ($wantAntigravity) {
    $agDir = Join-Path $userHomeFull '.gemini\config'
    if (-not $SkipRules) {
        Update-GlobalRules (Join-Path $agDir 'AGENTS.md') 'Antigravity'
    }
}

if ($wantCodex) {
    $codexDir = Join-Path $userHomeFull '.codex'
    if (-not $SkipRules) {
        Update-GlobalRules (Join-Path $codexDir 'AGENTS.md') 'Codex'
    }
}

if ($DryRun) {
    Write-Output 'DryRun complete. No files were modified.'
} elseif ($Remove) {
    Write-Output 'AI Sounds MCP removal complete. Restart affected Agent clients to take effect.'
} else {
    Write-Output 'AI Sounds MCP setup complete. Restart affected Agent clients to take effect.'
}
