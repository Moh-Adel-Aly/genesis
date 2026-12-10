<#
.SYNOPSIS
  Reproducible build of the GENESIS Spike Note FX (.bwdevice) for Bitwig Studio 6.1.7, Windows x64.

.DESCRIPTION
  Uses the polarity/bitwig-devices builder as a LOCAL EXTERNAL TOOL (ADR 0001
  amendment 2026-12-10): it runs from a scratch working copy pinned to
  $BuilderCommit; no polarity file is copied into this repository. This script:
    1. checks the working copy is at the pinned commit with no tracked changes
       (cloning it from -BuilderSource and creating the venv/host tools if missing),
    2. stages host/nitro/genesis-spike into <work>/devices/genesis-spike,
    3. runs the simulated DSP tests (exact 6.1.7 compiler IR, JIT),
    4. runs the offline preflight (upstream device_preflight via genesis_preflight.py
       plus the 6.1.7 NitroFile reader check),
    5. builds the artifact, checks it is byte-identical to the preflighted one,
    6. copies it to $OutDir and prints builder commit, jar hashes and SHA-256.
  Nothing here launches or modifies Bitwig, Patchbay or %LOCALAPPDATA%\BML.
  Offline results only; host behaviour must be tested in Bitwig.
#>
[CmdletBinding()]
param(
    [string]$Scratch = 'C:\Users\Senchi\AppData\Local\Temp\claude\s\597758912414\scratchpad',
    [string]$BuilderSource = '',
    [string]$WorkRoot = '',
    [string]$Venv = '',
    [string]$BitwigDir = 'C:\Program Files\Bitwig Studio',
    [string]$Javac = '',
    [string]$VcVars = 'D:\BuildTools\VC\Auxiliary\Build\vcvars64.bat',
    [string]$OutDir = 'C:\BML-devices\genesis',
    [switch]$SkipDspTests
)
$ErrorActionPreference = 'Stop'
$BuilderCommit = '9a0748c54d90ad325a781d075e8d60aebdc294b3'
$ProfileId = 'windows-x86_64-bitwig-6.1.7'
$DeviceName = 'GENESIS Spike'
$ProjectId = 'genesis.spike'

if (-not $BuilderSource) { $BuilderSource = Join-Path $Scratch 'upstream\bitwig-devices' }
if (-not $WorkRoot) { $WorkRoot = Join-Path $Scratch 'build\bitwig-devices' }
if (-not $Venv) { $Venv = Join-Path $Scratch 'builder-venv' }
if (-not $Javac) {
    $Javac = (Get-ChildItem 'C:\Program Files\Eclipse Adoptium\jdk-*\bin\javac.exe' |
              Sort-Object FullName -Descending | Select-Object -First 1).FullName
}
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Source = Join-Path $Here 'genesis-spike'
$Python = Join-Path $Venv 'Scripts\python.exe'
$Inputs = Join-Path $WorkRoot "local\host-tools\$ProfileId\compiler-inputs.json"

function Invoke-Checked([string]$Label, [scriptblock]$Block) {
    Write-Host "== $Label"
    # Native tools log to stderr; keep it as text (Windows PowerShell 5.1 would
    # otherwise turn it into terminating errors) and judge by the exit code.
    $ErrorActionPreference = 'Continue'
    & $Block 2>&1 | ForEach-Object {
        if ($_ -is [System.Management.Automation.ErrorRecord]) { Write-Host "$($_.TargetObject)" } else { Write-Host "$_" }
    }
    $code = $LASTEXITCODE
    $ErrorActionPreference = 'Stop'
    if ($code -ne 0) { throw "$Label failed (exit $code)" }
}

# 1. Pinned external builder working copy.
if (-not (Test-Path (Join-Path $WorkRoot '.git'))) {
    Invoke-Checked 'Clone builder working copy' { git clone -q $BuilderSource $WorkRoot }
    Invoke-Checked 'Checkout pinned builder commit' { git -C $WorkRoot checkout -q $BuilderCommit }
}
$head = (git -C $WorkRoot rev-parse HEAD).Trim()
if ($head -ne $BuilderCommit) { throw "Builder working copy is at $head, expected $BuilderCommit" }
$dirty = git -C $WorkRoot status --porcelain --untracked-files=no
if ($dirty) { throw "Builder working copy has tracked changes:`n$dirty" }

if (-not (Test-Path $Python)) {
    Invoke-Checked 'Create builder venv' { py -3.12 -m venv $Venv }
    Invoke-Checked 'Install nitro_ast' { & $Python -m pip install -q --disable-pip-version-check --no-deps -e (Join-Path $WorkRoot 'tools\nitro_ast') }
    Invoke-Checked 'Install pinned preflight requirements' { & $Python -m pip install -q --disable-pip-version-check -r (Join-Path $WorkRoot 'scripts\requirements-preflight.txt') }
}
if (-not (Test-Path $Inputs)) {
    $jar = Join-Path $BitwigDir 'bin\bitwig.jar'; $libs = Join-Path $BitwigDir 'bin\libs.jar'
    $java = Join-Path $BitwigDir 'jre\bin\java.exe'
    $cmd = "`"$VcVars`" >nul && set PATH=%USERPROFILE%\.cargo\bin;%PATH% && cd /d `"$WorkRoot`" && " +
           "`"$Python`" scripts\build-local-host-tools.py --profile-id $ProfileId --jar `"$jar`" --libs `"$libs`" --java `"$java`" --javac `"$Javac`""
    Invoke-Checked 'Build document codec and Nitro bridge (reads Bitwig jars, writes only to the working copy)' { cmd /c $cmd }
}

# 2. Stage GENESIS source into the builder tree.
$Stage = Join-Path $WorkRoot 'devices\genesis-spike'
if (Test-Path $Stage) { Remove-Item -Recurse -Force $Stage }
New-Item -ItemType Directory -Force $Stage | Out-Null
Get-ChildItem -File $Source | Where-Object { $_.Extension -in '.nitro', '.sksl', '.json', '.py' } |
    Copy-Item -Destination $Stage
$env:GENESIS_BUILDER_ROOT = $WorkRoot
$env:PYTHONPATH = $WorkRoot

Push-Location $WorkRoot
try {
    # 3. Simulated DSP tests on the exact compiler's IR.
    if (-not $SkipDspTests) {
        Invoke-Checked 'Simulated DSP tests (6.1.7 compiler IR, llvmlite JIT; not a host test)' {
            & $Python (Join-Path $Stage 'test_dsp.py')
        }
    }

    # 4. Offline preflight.
    $ReportDir = Join-Path $WorkRoot "build\preflight\$ProjectId"
    New-Item -ItemType Directory -Force $ReportDir | Out-Null
    $Report = Join-Path $ReportDir 'genesis-report.json'
    Invoke-Checked 'Offline preflight (upstream device_preflight + 6.1.7 reader check)' {
        & $Python (Join-Path $Here 'genesis_preflight.py') --builder-root $WorkRoot --workspace $Stage `
            --compiler-inputs $Inputs --report $Report
    }
    $reportJson = Get-Content $Report -Raw | ConvertFrom-Json
    if ($reportJson.genesis.status -ne 'pass') { throw 'Preflight did not pass' }

    # 5. Build and bind to the preflighted bytes.
    Invoke-Checked 'Build artifact' { & $Python (Join-Path $Stage 'build.py') --compiler-inputs $Inputs }
    $Artifact = Join-Path $Stage "build\windows-6.1.7\$DeviceName.bwdevice"
    $sha = (Get-FileHash -Algorithm SHA256 -LiteralPath $Artifact).Hash.ToLowerInvariant()
    if ($sha -ne $reportJson.artifactSha256) {
        throw "Built file $sha does not match the preflighted artifact $($reportJson.artifactSha256)"
    }
} finally {
    Pop-Location
}

# 6. Publish to the Patchbay-scanned folder.
New-Item -ItemType Directory -Force $OutDir | Out-Null
$Target = Join-Path $OutDir "$DeviceName.bwdevice"
Copy-Item -LiteralPath $Artifact -Destination $Target -Force
$copied = (Get-FileHash -Algorithm SHA256 -LiteralPath $Target).Hash.ToLowerInvariant()
if ($copied -ne $sha) { throw 'Copied artifact hash differs' }

$compilerInputs = Get-Content $Inputs -Raw | ConvertFrom-Json
Write-Host ''
Write-Host "Builder           : polarity/bitwig-devices @ $head (working copy $WorkRoot)"
Write-Host "Compiler profile  : $ProfileId"
Write-Host "bitwig.jar SHA-256: $((Get-FileHash -Algorithm SHA256 -LiteralPath $compilerInputs.jar).Hash.ToLowerInvariant())"
Write-Host "libs.jar SHA-256  : $((Get-FileHash -Algorithm SHA256 -LiteralPath $compilerInputs.libs).Hash.ToLowerInvariant())"
Write-Host "Preflight         : $($reportJson.genesis.status.ToUpper()) (upstream gate $($reportJson.status), $($reportJson.decision); reader $($reportJson.genesis.readerCheck.status))"
Write-Host "Preflight report  : $Report"
Write-Host "Artifact          : $Target"
Write-Host "Artifact SHA-256  : $sha"
Write-Host 'Host status       : NOT host-tested. Restart Bitwig (via Patchbay) to register a new or changed device file.'
