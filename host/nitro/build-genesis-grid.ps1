<#
.SYNOPSIS
  Reproducible build of the GENESIS Grid module (.bwmodule) for Bitwig Studio 6.1.7, Windows x64.

.DESCRIPTION
  Uses the polarity/bitwig-devices builder as a LOCAL EXTERNAL TOOL (ADR 0001
  amendment 2026-12-10) from its own scratch working copy pinned to
  $BuilderCommit; no polarity file is copied into this repository. This script:
    1. checks the working copy is at the pinned commit with no tracked changes
       (cloning it from -BuilderSource and building the host tools if missing),
    2. stages host/nitro/genesis-grid into <work>/grid-modules/genesis-grid and its
       DSP test into <work>/tests/test_genesis_grid.py (the upstream gate runs it there),
    3. runs the simulated DSP tests (exact 6.1.7 compiler IR, llvmlite JIT),
    4. runs upstream's Grid module gate (scripts/modulator_preflight.py,
       source-document profile: semantic analysis mono + polyphonic, DSP tests,
       deterministic build, document roundtrip, Grid module ABI, document lints),
    5. builds the artifact and checks it equals the gate's deterministic build,
    6. copies it to -OutDir (default: scratch, NOT the Patchbay folder) and prints
       builder commit, jar hashes and SHA-256. Only -Install also copies it to
       -InstallDir (C:\BML-devices\genesis).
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
    [string]$OutDir = '',
    [switch]$Install,
    [string]$InstallDir = 'C:\BML-devices\genesis',
    [switch]$SkipDspTests
)
$ErrorActionPreference = 'Stop'
$BuilderCommit = '9a0748c54d90ad325a781d075e8d60aebdc294b3'
$ProfileId = 'windows-x86_64-bitwig-6.1.7'
$ModuleName = 'GENESIS Grid'

if (-not $BuilderSource) { $BuilderSource = Join-Path $Scratch 'upstream\bitwig-devices' }
# Own working copy: host/nitro/build.ps1 uses <scratch>\build\bitwig-devices concurrently.
if (-not $WorkRoot) { $WorkRoot = Join-Path $Scratch 'genesis-grid-work\bitwig-devices' }
if (-not $Venv) { $Venv = Join-Path $Scratch 'builder-venv' }
if (-not $OutDir) { $OutDir = Join-Path $Scratch 'genesis-grid-out' }
if (-not $Javac) {
    $Javac = (Get-ChildItem 'C:\Program Files\Eclipse Adoptium\jdk-*\bin\javac.exe' |
              Sort-Object FullName -Descending | Select-Object -First 1).FullName
}
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Repo = (Resolve-Path (Join-Path $Here '..\..')).Path
$Source = Join-Path $Here 'genesis-grid'
$Python = Join-Path $Venv 'Scripts\python.exe'
$Inputs = Join-Path $WorkRoot "local\host-tools\$ProfileId\compiler-inputs.json"

function Invoke-Checked([string]$Label, [scriptblock]$Block) {
    Write-Host "== $Label"
    $ErrorActionPreference = 'Continue'
    $script:LastOutput = @()
    & $Block 2>&1 | ForEach-Object {
        $line = if ($_ -is [System.Management.Automation.ErrorRecord]) { "$($_.TargetObject)" } else { "$_" }
        $script:LastOutput += $line
        Write-Host $line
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
if (-not (Test-Path $Python)) { throw "Builder venv not found at $Venv (create it as host/nitro/build.ps1 does, or pass -Venv)" }
if (-not (Test-Path $Inputs)) {
    $jar = Join-Path $BitwigDir 'bin\bitwig.jar'; $libs = Join-Path $BitwigDir 'bin\libs.jar'
    $java = Join-Path $BitwigDir 'jre\bin\java.exe'
    $cmd = "`"$VcVars`" >nul && set PATH=%USERPROFILE%\.cargo\bin;%PATH% && cd /d `"$WorkRoot`" && " +
           "`"$Python`" scripts\build-local-host-tools.py --profile-id $ProfileId --jar `"$jar`" --libs `"$libs`" --java `"$java`" --javac `"$Javac`""
    Invoke-Checked 'Build document codec and Nitro bridge (reads Bitwig jars, writes only to the working copy)' { cmd /c $cmd }
}

# 2. Stage GENESIS source into the builder tree.
$Stage = Join-Path $WorkRoot 'grid-modules\genesis-grid'
if (Test-Path $Stage) { Remove-Item -Recurse -Force $Stage }
New-Item -ItemType Directory -Force $Stage | Out-Null
Get-ChildItem -File $Source | Where-Object { $_.Extension -in '.nitro', '.json', '.py' } | Copy-Item -Destination $Stage
$StagedTest = Join-Path $WorkRoot 'tests\test_genesis_grid.py'
Copy-Item -LiteralPath (Join-Path $Source 'test_dsp.py') -Destination $StagedTest -Force
$env:GENESIS_BUILDER_ROOT = $WorkRoot
$env:GENESIS_REPO_ROOT = $Repo
$env:GENESIS_GRID_SOURCE = Join-Path $Stage 'genesis_grid.nitro'
$env:BITWIG_PREFLIGHT_COMPILER_INPUTS = $Inputs
$env:PYTHONPATH = $WorkRoot

Push-Location $WorkRoot
try {
    # 3. Simulated DSP tests on the exact compiler's IR.
    if (-not $SkipDspTests) {
        Invoke-Checked 'Simulated DSP tests (6.1.7 compiler IR, llvmlite JIT; not a host test)' {
            & $Python (Join-Path $Stage 'test_dsp.py')
        }
    }

    # 4. Upstream Grid module gate (source-document profile).
    Invoke-Checked 'Offline Grid module gate (upstream scripts/modulator_preflight.py)' {
        & $Python scripts\modulator_preflight.py $Stage --project-file (Join-Path $Stage 'bitwig-project.json') `
            --compiler-inputs $Inputs
    }
    $gate = $script:LastOutput -join "`n"
    if ($gate -notmatch 'Preflight result: PASS') { throw 'Grid module gate did not pass' }
    if ($gate -notmatch 'Deterministic build: SHA-256 ([0-9a-f]{64})') { throw 'Gate reported no build hash' }
    $gateSha = $Matches[1]

    # 5. Build and bind to the gated bytes.
    $Artifact = Join-Path $Stage "build\windows-6.1.7\$ModuleName.bwmodule"
    Invoke-Checked 'Build artifact' { & $Python (Join-Path $Stage 'build.py') --compiler-inputs $Inputs --output $Artifact }
    $sha = (Get-FileHash -Algorithm SHA256 -LiteralPath $Artifact).Hash.ToLowerInvariant()
    if ($sha -ne $gateSha) { throw "Built file $sha does not match the gate's deterministic build $gateSha" }
    Invoke-Checked 'Bitwig 6.1.7 NitroFile reader on the embedded payload' {
        & $Python (Join-Path $Stage 'reader_check.py') $Artifact --compiler-inputs $Inputs
    }
} finally {
    Pop-Location
}

# 6. Output (scratch by default; the Patchbay-scanned folder only with -Install).
New-Item -ItemType Directory -Force $OutDir | Out-Null
$Target = Join-Path $OutDir "$ModuleName.bwmodule"
Copy-Item -LiteralPath $Artifact -Destination $Target -Force
if ((Get-FileHash -Algorithm SHA256 -LiteralPath $Target).Hash.ToLowerInvariant() -ne $sha) { throw 'Copied artifact hash differs' }
if ($Install) {
    New-Item -ItemType Directory -Force $InstallDir | Out-Null
    $Installed = Join-Path $InstallDir "$ModuleName.bwmodule"
    Copy-Item -LiteralPath $Artifact -Destination $Installed -Force
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $Installed).Hash.ToLowerInvariant() -ne $sha) { throw 'Installed artifact hash differs' }
}

$compilerInputs = Get-Content $Inputs -Raw | ConvertFrom-Json
Write-Host ''
Write-Host "Builder           : polarity/bitwig-devices @ $head (working copy $WorkRoot)"
Write-Host "Compiler profile  : $ProfileId"
Write-Host "bitwig.jar SHA-256: $((Get-FileHash -Algorithm SHA256 -LiteralPath $compilerInputs.jar).Hash.ToLowerInvariant())"
Write-Host "libs.jar SHA-256  : $((Get-FileHash -Algorithm SHA256 -LiteralPath $compilerInputs.libs).Hash.ToLowerInvariant())"
Write-Host "Nitro source      : $((Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $Source 'genesis_grid.nitro')).Hash.ToLowerInvariant())"
Write-Host "Grid module gate  : PASS (upstream modulator_preflight.py, source-document profile)"
Write-Host "Artifact          : $Target"
if ($Install) { Write-Host "Installed         : $Installed" }
Write-Host "Artifact SHA-256  : $sha"
Write-Host 'Host status       : NOT host-tested. Restart Bitwig (via Patchbay) after installing to register a new or changed module file.'
