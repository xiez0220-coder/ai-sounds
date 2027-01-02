# Run in Windows PowerShell 5.1. All files live in a unique project-local sandbox.
param([string]$Python = 'python.exe')
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1) { throw 'Requires Windows PowerShell 5.1' }
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot ("临时 MCP ' [x] " + [guid]::NewGuid().ToString('N'))))
$setup = Join-Path (Split-Path -Parent $PSScriptRoot) 'tools\setup-mcp.ps1'
$profileRoot = Join-Path $root '测试 用户'
$toml = Join-Path $profileRoot '.codex\config.toml'
$json = Join-Path $profileRoot '.gemini\config\mcp_config.json'
$rules = Join-Path $profileRoot '.codex\AGENTS.md'
$encoding = [Text.UTF8Encoding]::new($false)
$previous = @($env:AI_SOUNDS_RUNTIME, $env:AI_SOUNDS_PRIVATE, $env:TEMP, $env:TMP)
$script:passed = 0
function Assert-SetupCase([bool]$Success, [string]$Label) {
    if (-not $Success) { throw "FAIL $Label" }
    $script:passed++
    Write-Output "PASS $Label"
}
function Invoke-SetupTest {
    & $setup -UserHome $profileRoot @args | Out-Null
}
function Get-SetupDigest {
    foreach ($file in @($toml,$json,$rules,(Join-Path $profileRoot '.gemini\config\AGENTS.md'))) {
        (Get-FileHash -LiteralPath $file).Hash
    }
}
try {
    $null = [IO.Directory]::CreateDirectory($root)
    $env:TEMP = $env:TMP = $root
    $env:AI_SOUNDS_RUNTIME = Join-Path $root 'rt'
    $env:AI_SOUNDS_PRIVATE = Join-Path $root 'private'
    & $Python -I -B -m venv --without-pip (Join-Path $env:AI_SOUNDS_RUNTIME 'env\speech')
    if ($LASTEXITCODE -ne 0) { throw 'temporary venv failed' }
    Invoke-SetupTest -DryRun
    Assert-SetupCase (-not [IO.Directory]::Exists($profileRoot)) 'dry run without files'
    Invoke-SetupTest
    $doc = [IO.File]::ReadAllText($json) | ConvertFrom-Json
    $server = $doc.mcpServers.'ai-sounds'
    Assert-SetupCase ($server.args[1] -eq '-P' -and $server.env.AI_SOUNDS_PRIVATE -eq $env:AI_SOUNDS_PRIVATE -and $server.cwd -eq $server.env.PYTHONPATH -and [IO.File]::ReadAllText($toml).Contains('"-P"')) 'fresh install, safe path, Unicode, apostrophe and brackets'
    $other = Join-Path $root '工作区'
    $null = [IO.Directory]::CreateDirectory($other)
    [IO.File]::WriteAllText((Join-Path $other 'aisounds.py'), "raise RuntimeError('untrusted')", $encoding)
    $previousSearchPath = $env:PYTHONPATH
    Push-Location -LiteralPath $other
    try {
        $env:PYTHONPATH = $server.env.PYTHONPATH
        & $server.command $server.args[0] $server.args[1] -c "import aisounds, pathlib, os; assert pathlib.Path(aisounds.__file__).parents[1] == pathlib.Path(os.environ['PYTHONPATH'])"
        Assert-SetupCase ($LASTEXITCODE -eq 0) 'foreign working directory cannot shadow trusted package'
    } finally {
        Pop-Location
        $env:PYTHONPATH = $previousSearchPath
    }
    foreach ($file in @($toml,$json,$rules)) {
        if ([IO.File]::ReadAllBytes($file)[0] -eq 239) { throw 'unexpected UTF-8 BOM' }
    }
    $digest = (Get-SetupDigest) -join ','
    Invoke-SetupTest
    Assert-SetupCase ($digest -eq ((Get-SetupDigest) -join ',')) 'idempotent install and UTF-8 without BOM'
    Invoke-SetupTest -DryRun -Remove
    Assert-SetupCase ($digest -eq ((Get-SetupDigest) -join ',')) 'remove dry run'
    Invoke-SetupTest -Remove
    Assert-SetupCase (-not [IO.File]::ReadAllText($toml).Contains('ai_sounds') -and -not [IO.File]::ReadAllText($json).Contains('ai-sounds') -and -not [IO.File]::ReadAllText($rules).Contains('ai-sounds')) 'remove managed entries'
    $existing = @"
[settings]
"key.with.dot" = """
[mcp_servers.ai_sounds]
[[skills.config]]
"""
[[skills.config]]
path = "中文"
enabled = true
[mcp_servers."other"]
args = ["x"]
"@
    $originalJson = '{"mcpServers":{"other":{"args":["only"],"empty":[]}},"items":[[1]]}'
    [IO.File]::WriteAllText($toml, $existing, $encoding)
    [IO.File]::WriteAllText($json, $originalJson, $encoding)
    Invoke-SetupTest
    Assert-SetupCase ([IO.File]::ReadAllText($toml).StartsWith($existing)) 'ordinary and array tables, quoted keys, multiline string'
    $doc = [IO.File]::ReadAllText($json) | ConvertFrom-Json
    Assert-SetupCase ($doc.mcpServers.other.args -is [array] -and $doc.mcpServers.other.args.Count -eq 1 -and $doc.mcpServers.other.empty.Count -eq 0 -and $doc.items[0] -is [array]) 'JSON arrays and other servers'
    Invoke-SetupTest -Remove
    Assert-SetupCase ([IO.File]::ReadAllText($toml).TrimEnd() -eq $existing.TrimEnd()) 'remove preserves unrelated tables'
    [IO.File]::WriteAllText($toml, "[mcp_servers.ai_sounds]"+[Environment]::NewLine+"command='other'"+[Environment]::NewLine+$existing, $encoding)
    [IO.File]::WriteAllText($json, '{"mcpServers":{"ai-sounds":{"command":"other"}}}', $encoding)
    $digest = (Get-SetupDigest) -join ','
    Invoke-SetupTest -Remove
    Assert-SetupCase ($digest -eq ((Get-SetupDigest) -join ',')) 'unmanaged removal skipped'
    $failed = $false
    try { Invoke-SetupTest 2>$null } catch { $failed = $true }
    Assert-SetupCase ($failed -and $digest -eq ((Get-SetupDigest) -join ',')) 'unmanaged installation refused'
    [IO.File]::WriteAllText($toml, $existing, $encoding)
    $lock = [IO.File]::Open($toml, 'Open', 'Read', 'Read')
    $failed = $false
    try { Invoke-SetupTest -Target codex 2>$null } catch { $failed = $true } finally { $lock.Dispose() }
    Assert-SetupCase ($failed -and [IO.File]::ReadAllText($toml) -eq $existing) 'atomic replacement failure preserves original'
    Write-Output "Windows PowerShell $($PSVersionTable.PSVersion) - $script:passed passed"
} finally {
    $env:AI_SOUNDS_RUNTIME, $env:AI_SOUNDS_PRIVATE, $env:TEMP, $env:TMP = $previous
    if ([IO.Path]::GetDirectoryName($root) -eq $PSScriptRoot -and [IO.Directory]::Exists($root)) {
        Remove-Item -LiteralPath $root -Recurse -Force
    }
}
