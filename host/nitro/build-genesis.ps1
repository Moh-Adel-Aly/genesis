<#
.SYNOPSIS
  Reproducible build of the GENESIS Note FX device for Bitwig Studio 6.1.7, Windows x64.

.DESCRIPTION
  Same pipeline as build-bank-spike.ps1, for host/nitro/genesis:
    1. checks that the external builder working copy is at the pinned commit with no tracked changes
       (build.ps1 creates such a working copy, venv and compiler inputs; pass -WorkRoot/-Venv to reuse one),
    2. stages host/nitro/genesis (+ genesis-bank-spike/bank_protocol.py) into <work>/devices/genesis,
    3. runs the simulated DSP tests (exact 6.1.7 compiler IR, llvmlite JIT; parity with core/genesis_core),
    4. runs the offline preflight (genesis_preflight.py),
    5. builds the artifact and checks it is byte-identical to the preflighted one,
    6. copies it to $OutDir (and, only with -Install, to C:\BML-devices\genesis) and prints the hashes.
  This script does not launch or modify Bitwig, its settings, Patchbay or %LOCALAPPDATA%\BML.
#>
[CmdletBinding()]
param(
    [string]$Scratch = 'C:\Users\Senchi\AppData\Local\Temp\claude\s\597758912414\scratchpad',
    [string]$WorkRoot = '',
    [string]$Venv = '',
    [string]$OutDir = '',
    [switch]$Install,
    [string]$InstallDir = 'C:\BML-devices\genesis',
    [switch]$SkipDspTests
)
$ErrorActionPreference = 'Stop'
$BuilderCommit = '9a0748c54d90ad325a781d075e8d60aebdc294b3'
$ProfileId = 'windows-x86_64-bitwig-6.1.7'
$DeviceName = 'GENESIS'
$ProjectId = 'genesis.device'
$Folder = 'genesis'

if (-not $WorkRoot) { $WorkRoot = Join-Path $Scratch 'genesis-device-build\bitwig-devices' }
if (-not $Venv) { $Venv = Join-Path $Scratch 'builder-venv' }
if (-not $OutDir) { $OutDir = Join-Path $Scratch 'genesis-device-out' }
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Repo = (Resolve-Path (Join-Path $Here '..\..')).Path
$Source = Join-Path $Here $Folder
$Protocol = Join-Path $Here 'genesis-bank-spike\bank_protocol.py'
$Python = Join-Path $Venv 'Scripts\python.exe'
$Inputs = Join-Path $WorkRoot "local\host-tools\$ProfileId\compiler-inputs.json"

function Invoke-Checked([string]$Label, [scriptblock]$Block) {
    Write-Host "== $Label"
    $ErrorActionPreference = 'Continue'
    & $Block 2>&1 | ForEach-Object {
        if ($_ -is [System.Management.Automation.ErrorRecord]) { Write-Host "$($_.TargetObject)" } else { Write-Host "$_" }
    }
    $code = $LASTEXITCODE
    $ErrorActionPreference = 'Stop'
    if ($code -ne 0) { throw "$Label failed (exit $code)" }
}

foreach ($required in @((Join-Path $WorkRoot '.git'), $Python, $Inputs, $Protocol)) {
    if (-not (Test-Path $required)) { throw "Missing $required - run host\nitro\build.ps1 once to create the builder environment." }
}
$head = (git -C $WorkRoot rev-parse HEAD).Trim()
if ($head -ne $BuilderCommit) { throw "Builder working copy is at $head, expected $BuilderCommit" }
$dirty = git -C $WorkRoot status --porcelain --untracked-files=no
if ($dirty) { throw "Builder working copy has tracked changes:`n$dirty" }

$Stage = Join-Path $WorkRoot "devices\$Folder"
if (Test-Path $Stage) { Remove-Item -Recurse -Force $Stage }
New-Item -ItemType Directory -Force $Stage | Out-Null
Get-ChildItem -File $Source | Where-Object { $_.Extension -in '.nitro', '.sksl', '.json', '.py' } |
    Copy-Item -Destination $Stage
Copy-Item -LiteralPath $Protocol -Destination $Stage
$env:GENESIS_BUILDER_ROOT = $WorkRoot
$env:GENESIS_REPO = $Repo
$env:PYTHONPATH = $WorkRoot

Push-Location $WorkRoot
try {
    if (-not $SkipDspTests) {
        Invoke-Checked 'Simulated DSP tests (6.1.7 compiler IR, llvmlite JIT; not a host test)' {
            & $Python (Join-Path $Stage 'test_dsp.py')
        }
    }
    $ReportDir = Join-Path $WorkRoot "build\preflight\$ProjectId"
    New-Item -ItemType Directory -Force $ReportDir | Out-Null
    $Report = Join-Path $ReportDir 'genesis-report.json'
    Invoke-Checked 'Offline preflight (upstream device_preflight + 6.1.7 reader check)' {
        & $Python (Join-Path $Here 'genesis_preflight.py') --builder-root $WorkRoot --workspace $Stage `
            --compiler-inputs $Inputs --report $Report
    }
    $reportJson = Get-Content $Report -Raw | ConvertFrom-Json
    if ($reportJson.genesis.status -ne 'pass') { throw 'Preflight did not pass' }

    Invoke-Checked 'Build artifact' { & $Python (Join-Path $Stage 'build.py') --compiler-inputs $Inputs }
    $Artifact = Join-Path $Stage "build\windows-6.1.7\$DeviceName.bwdevice"
    $sha = (Get-FileHash -Algorithm SHA256 -LiteralPath $Artifact).Hash.ToLowerInvariant()
    if ($sha -ne $reportJson.artifactSha256) {
        throw "Built file $sha does not match the preflighted artifact $($reportJson.artifactSha256)"
    }
} finally {
    Pop-Location
}

$Targets = @($OutDir)
if ($Install) { $Targets += $InstallDir }
$Copies = @()
foreach ($dir in $Targets) {
    New-Item -ItemType Directory -Force $dir | Out-Null
    $Target = Join-Path $dir "$DeviceName.bwdevice"
    Copy-Item -LiteralPath $Artifact -Destination $Target -Force
    $copied = (Get-FileHash -Algorithm SHA256 -LiteralPath $Target).Hash.ToLowerInvariant()
    if ($copied -ne $sha) { throw "Copied artifact hash differs: $Target" }
    $Copies += $Target
}

$compilerInputs = Get-Content $Inputs -Raw | ConvertFrom-Json
Write-Host ''
Write-Host "Builder           : polarity/bitwig-devices @ $head (working copy $WorkRoot)"
Write-Host "Compiler profile  : $ProfileId"
Write-Host "bitwig.jar SHA-256: $((Get-FileHash -Algorithm SHA256 -LiteralPath $compilerInputs.jar).Hash.ToLowerInvariant())"
Write-Host "libs.jar SHA-256  : $((Get-FileHash -Algorithm SHA256 -LiteralPath $compilerInputs.libs).Hash.ToLowerInvariant())"
Write-Host "Preflight         : $($reportJson.genesis.status.ToUpper()) (upstream gate $($reportJson.status), $($reportJson.decision); reader $($reportJson.genesis.readerCheck.status))"
Write-Host "Preflight report  : $Report"
foreach ($copy in $Copies) { Write-Host "Artifact          : $copy" }
Write-Host "Artifact SHA-256  : $sha"
if (-not $Install) { Write-Host 'Install           : skipped (pass -Install to copy into C:\BML-devices\genesis)' }
Write-Host 'Host status       : NOT host-tested. Restart Bitwig (via Patchbay) to register a new or changed device file.'
