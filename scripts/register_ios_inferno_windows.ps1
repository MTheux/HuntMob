# Register a previously compiled, pinned Inferno binary on an owned Windows worker.
# This only inventories the engine; it does not boot firmware or authorize app testing.
[CmdletBinding()]
param([string]$Output = "$env:LOCALAPPDATA\HuntMob\research\ios-engine")

$ErrorActionPreference = 'Stop'
$Pin = 'cc4302a99167abec69b714cfd00c38caece7e7de'
$Source = Join-Path $Output 'source'
$Binary = Join-Path $Output 'build\qemu-system-aarch64.exe'
$Receipt = Join-Path $Output 'build-receipt.json'
$Bash = 'C:\msys64\usr\bin\bash.exe'
$Git = Get-Command git.exe -ErrorAction SilentlyContinue
if (-not $Git -or -not (Test-Path -LiteralPath $Bash -PathType Leaf)) {
    throw 'Git for Windows and MSYS2 UCRT64 are required.'
}
if (-not (Test-Path -LiteralPath $Source -PathType Container) -or
    -not (Test-Path -LiteralPath $Binary -PathType Leaf)) {
    throw 'Pinned source worktree and compiled binary are required.'
}
$Revision = (& $Git.Source -C $Source rev-parse HEAD | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or $Revision -ne $Pin) {
    throw 'The compiled source worktree is not at the pinned Inferno revision.'
}
$Status = & $Git.Source -C $Source status --porcelain
if ($LASTEXITCODE -ne 0 -or $Status) {
    throw 'The source worktree has uncommitted changes.'
}
$MsysBinary = (& $Bash -lc 'cygpath -u "$1"' -- $Binary | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or -not $MsysBinary) {
    throw 'Unable to resolve the binary path in MSYS2.'
}
$Version = (& $Bash -lc "export PATH=/ucrt64/bin:/usr/bin; '$MsysBinary' --version" | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or $Version -notmatch 'ChefKiss|Inferno') {
    throw 'The candidate did not identify itself as Inferno.'
}
$Machines = (& $Bash -lc "export PATH=/ucrt64/bin:/usr/bin; '$MsysBinary' -machine help" | Out-String)
if ($LASTEXITCODE -ne 0 -or $Machines -notmatch '(?im)^\S*t8030\s') {
    throw 'The compiled candidate does not expose a t8030 machine.'
}
$Hash = (Get-FileHash -LiteralPath $Binary -Algorithm SHA256).Hash.ToLowerInvariant()
$Final = [ordered]@{
    schema = 1
    provider = 'inferno'
    purpose = 'windows-t8030-engine-inventory'
    host_system = 'Windows'
    host_architecture = $env:PROCESSOR_ARCHITECTURE
    revision = $Pin
    state = 'compiled'
    ready = $false
    binary = (Resolve-Path -LiteralPath $Binary).Path
    binary_sha256 = $Hash
    version = ($Version -split "`r?`n")[0]
    machine_t8030 = $true
    firmware_included = $false
    dmg_lzfse_supported = $true
    firmware_boot_validated = $false
    springboard_validated = $false
    ipa_execution_validated = $false
}
$Json = $Final | ConvertTo-Json -Depth 5
[System.IO.File]::WriteAllText($Receipt, $Json, (New-Object System.Text.UTF8Encoding($false)))
$Final | ConvertTo-Json -Depth 5
