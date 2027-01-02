# powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\setup.ps1 -VerifyOnly
# Fresh installation requires -AcceptModelTerms. See docs/10-run.md before using the models.
[CmdletBinding()]
param(
    [switch]$VerifyOnly,
    [switch]$AcceptModelTerms,
    [switch]$SkipDsh,
    [switch]$Diagnostics,
    [ValidateSet('default', 'cn')]
    [string]$Mirror = 'default'
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$rt = if ($env:AI_SOUNDS_RUNTIME) { $env:AI_SOUNDS_RUNTIME } else { 'D:\AI-Sounds-Runtime' }
$privateRoot = if ($env:AI_SOUNDS_PRIVATE) { $env:AI_SOUNDS_PRIVATE } else { 'D:\AI-Sounds-Private' }
$rt = [IO.Path]::GetFullPath($rt).TrimEnd([char]'\')
$privateRoot = [IO.Path]::GetFullPath($privateRoot).TrimEnd([char]'\')
function Assert-ProcessOk([string] $Step) {
    if ($LASTEXITCODE -ne 0) { throw "$Step failed ($LASTEXITCODE)" }
}
function Assert-LocalTree([string] $Directory) {
    $node = [IO.DirectoryInfo]::new($Directory)
    while ($null -ne $node) {
        if ($node.Exists -and ($node.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Unexpected reparse point under $Directory"
        }
        $node = $node.Parent
    }
}
if ((-not $VerifyOnly) -and (-not $AcceptModelTerms)) {
    throw 'Read docs/10-run.md and upstream terms first. Use -VerifyOnly for an existing copy.'
}
foreach ($folder in @($rt, $privateRoot)) {
    if ($folder -notmatch '^[a-zA-Z]:\\[^\\]' -or $folder -eq $repo -or
        $folder.StartsWith($repo + '\',[StringComparison]::OrdinalIgnoreCase) -or
        $repo.StartsWith($folder + '\',[StringComparison]::OrdinalIgnoreCase)) {
        throw "Separate, local data directories required: $folder"
    }
    Assert-LocalTree $folder
}
if ($rt -eq $privateRoot -or $rt.StartsWith($privateRoot+'\',[StringComparison]::OrdinalIgnoreCase) -or
    $privateRoot.StartsWith($rt+'\',[StringComparison]::OrdinalIgnoreCase)) { throw 'Separate runtime and private data.' }
$me = [Security.Principal.WindowsIdentity]::GetCurrent().User
if (-not (Test-Path -LiteralPath $privateRoot -PathType Container)) {
    if ($VerifyOnly) { throw 'Private directory is missing.' }
    $null = New-Item -ItemType Directory -Path $privateRoot
    $acl = Get-Acl -LiteralPath $privateRoot
    $acl.SetAccessRuleProtection($true,$false)
    $rule = [Security.AccessControl.FileSystemAccessRule]::new($me,'FullControl','ContainerInherit, ObjectInherit','None','Allow')
    $acl.SetAccessRule($rule)
    Set-Acl -LiteralPath $privateRoot -AclObject $acl
}
$acl = Get-Acl -LiteralPath $privateRoot
$rules = $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])
if ((-not $acl.AreAccessRulesProtected) -or $rules.Count -ne 1 -or
    $rules[0].IdentityReference.Value -ne $me.Value -or $rules[0].AccessControlType -ne 'Allow' -or
    $rules[0].FileSystemRights -ne [Security.AccessControl.FileSystemRights]::FullControl) {
    throw 'Existing private ACL does not match. No permissions changed. Use a new empty private directory.'
}
$env:AI_SOUNDS_RUNTIME=$rt
$env:AI_SOUNDS_PRIVATE=$privateRoot
$env:PYTHONUTF8='1'
$env:PYTHONDONTWRITEBYTECODE='1'
$env:UV_PYTHON_INSTALL_DIR="$rt\env\py"
$env:UV_PYTHON_BIN_DIR="$rt\tools\bin"
$env:UV_CACHE_DIR="$rt\cache\uv"
$env:UV_PYTHON_PREFERENCE='only-managed'
$env:UV_SYSTEM_CERTS='true'
$env:UV_HTTP_TIMEOUT='100'
$env:UV_NO_PROGRESS='1'
$env:NO_PROXY='127.0.0.1,localhost,::1'
$env:TEMP="$rt\cache"
$env:TMP=$env:TEMP
$py="$rt\env\speech\Scripts\python.exe"
$uv="$rt\tools\uv\bin\uv.exe"
$dsh="$rt\engines\dsh-0.4"
$pypiIndex = if ($Mirror -eq 'cn') { 'https://pypi.tuna.tsinghua.edu.cn/simple' } else { 'https://pypi.org/simple' }
$npmRegistry = if ($Mirror -eq 'cn') { 'https://registry.npmmirror.com' } else { 'https://registry.npmjs.org' }
Push-Location -LiteralPath $repo
try {
    if (-not $VerifyOnly) {
        foreach ($f in @($rt,"$rt\cache","$rt\tools","$rt\env","$rt\models","$rt\downloads","$rt\engines")) {
            $null = New-Item -ItemType Directory -Path $f -Force
        }
        if (-not (Test-Path -LiteralPath $uv)) {
            & python -m pip install --no-cache-dir --disable-pip-version-check --only-binary=:all: -i $pypiIndex --target "$rt\tools\uv" uv==0.14.0
            Assert-ProcessOk 'Install local uv'
        }
        if (-not (Test-Path -LiteralPath $py)) {
            & $uv python install 3.12.16
            Assert-ProcessOk 'Install isolated Python'
            & $uv venv --python 3.12.16 "$rt\env\speech"
            Assert-ProcessOk 'Create environment'
        }
        & $uv pip install --python $py --index-url $pypiIndex --only-binary :all: -r requirements-windows.txt
        Assert-ProcessOk 'Install dependencies'
    }
    & $uv pip check --python $py --offline
    Assert-ProcessOk 'Check Python packages'
    $provisionArgs = @('-m','tools.provision','--mirror',$Mirror)
    if ($VerifyOnly) { $provisionArgs += '--verify-only' }
    if ($Diagnostics) { $provisionArgs += '--diagnostics' }
    & $py @provisionArgs
    Assert-ProcessOk 'Verify assets'
    if (-not $SkipDsh) {
        Assert-LocalTree $dsh
        if (-not (Test-Path -LiteralPath $dsh)) {
            if ($VerifyOnly) { throw 'Isolated DSH is missing.' }
            $null=New-Item -ItemType Directory -Path $dsh
        }
        foreach ($f in @('package.json','package-lock.json')) {
            $from = Join-Path "$repo\integrations\dsh" $f
            $to = Join-Path $dsh $f
            if (-not (Test-Path -LiteralPath $to) -and (-not $VerifyOnly)) {
                Copy-Item -LiteralPath $from -Destination $to
            }
            if ((Get-FileHash -LiteralPath $from).Hash -ne (Get-FileHash -LiteralPath $to).Hash) {
                throw 'Unexpected DSH package lock. Existing installation was left intact.'
            }
        }
        if ((-not $VerifyOnly) -and (-not (Test-Path -LiteralPath "$dsh\node_modules"))) {
            & npm.cmd ci --prefix $dsh --ignore-scripts --no-audit --no-fund --cache "$rt\cache\npm" --registry $npmRegistry
            Assert-ProcessOk 'Install isolated DSH'
        }
        foreach ($entry in @('node-win-x64\bin\node.exe','@deepseek-ai\dsh\lib\bin.js','@deepseek-ai\dsh-text-to-speech\lib\index.js')) {
            if (-not (Test-Path -LiteralPath "$dsh\node_modules\$entry" -PathType Leaf)) {
                throw "Incomplete isolated DSH module $entry. Preserve and rename the incomplete node_modules directory, then rerun setup. See docs/10-run.md."
            }
        }
        if (-not $VerifyOnly) {
            & $py -m aisounds.dsh prepare
            Assert-ProcessOk 'Register DSH adapter'
        }
        if (-not (Test-Path -LiteralPath "$dsh\node_modules\node-win-x64\bin\node.exe") -or
            -not (Test-Path -LiteralPath "$dsh\speech.yml")) { throw 'Incomplete DSH setup.' }
    }
    if (-not (Test-Path -LiteralPath "$privateRoot\voices\qinghe.breeze")) {
        if ($VerifyOnly) { throw 'Missing local test voice.' }
        & $py -m tools.voice design --seed 2027
        Assert-ProcessOk 'Design synthetic reference'
        & $py -m tools.voice encode --seed 2027
        Assert-ProcessOk 'Encode voice'
    }
    Write-Output 'AI Sounds is ready. See docs/10-run.md for startup and verification.'
} finally {
    Pop-Location
}
