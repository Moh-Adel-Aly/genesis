<#
.SYNOPSIS
  Build packaging\dist\GENESIS.exe (one file, windowed) with PyInstaller.

.DESCRIPTION
  Bundles: the launcher (packaging\launcher), genesis_service + genesis_core, mido/python-rtmidi,
  docs\setup.md + docs\troubleshooting.md, the install manifest and the built artifacts:
    -DeviceArtifact  GENESIS .bwdevice   (default: packaging\dist\GENESIS.bwdevice, as manifest.json)
    -BridgeArtifact  GENESIS Bridge .bwextension (default: host\extension\build\)
    -GridArtifact    GENESIS Grid module (optional; default: packaging\dist\GENESIS Grid.bwmodule)
  A missing device or bridge stops the build (Install would refuse without them). A missing
  Grid module is marked "bundled": false. This script builds no artifact itself.

  Needs a venv with the service + host + analysis + packaging extras and
  basic-pitch==0.4.0 (--no-deps). Default: the repo .venv; -Python picks another one.
  Use a venv on a SHORT path (e.g. C:\gv): onnxruntime / llvmlite cannot load their DLLs
  from very long folder paths, and the exe would then ship without song analysis.
  The exe is unsigned: Windows SmartScreen / antivirus may warn (docs/setup.md).
  Ends with GENESIS.exe --selftest (headless checks; installs nothing, opens no MIDI port,
  never connects to TCP 58017) unless -SkipSelftest.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File packaging\build_exe.ps1 -InstallPyInstaller
#>
[CmdletBinding()]
param(
    [string]$Python = '',
    [string]$DeviceArtifact = '',
    [string]$BridgeArtifact = '',
    [string]$GridArtifact = '',
    [switch]$InstallPyInstaller,
    [switch]$SkipSelftest
)
$ErrorActionPreference = 'Stop'
$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Py = if ($Python) { $Python } else { Join-Path $Repo '.venv\Scripts\python.exe' }
if (-not (Test-Path $Py)) { throw "No venv at $Py (python -m venv .venv; pip install -e "".[service,host,packaging]"")" }
if (-not $DeviceArtifact) { $DeviceArtifact = Join-Path $Repo 'packaging\dist\GENESIS.bwdevice' }
if (-not $BridgeArtifact) { $BridgeArtifact = Join-Path $Repo 'host\extension\build\GENESIS Bridge.bwextension' }
if (-not $GridArtifact) { $GridArtifact = Join-Path $Repo 'packaging\dist\GENESIS Grid.bwmodule' }
foreach ($req in @(@('device', $DeviceArtifact), @('bridge', $BridgeArtifact))) {
    if (-not (Test-Path -LiteralPath $req[1])) { throw "Required $($req[0]) artifact missing: $($req[1]) (build it first)" }
}

function Invoke-Native([string]$Label, [scriptblock]$Block) {
    Write-Host "== $Label"
    $ErrorActionPreference = 'Continue'
    & $Block 2>&1 | ForEach-Object { if ($_ -is [System.Management.Automation.ErrorRecord]) { Write-Host "$($_.TargetObject)" } else { Write-Host "$_" } }
    $code = $LASTEXITCODE
    $ErrorActionPreference = 'Stop'
    if ($code -ne 0) { throw "$Label failed (exit $code)" }
}

$pin = (Select-String -Path (Join-Path $Repo 'pyproject.toml') -Pattern 'pyinstaller==([0-9.]+)').Matches[0].Groups[1].Value
if ($InstallPyInstaller) { Invoke-Native "pip install pyinstaller==$pin" { & $Py -m pip install -q --disable-pip-version-check "pyinstaller==$pin" } }
$have = (& $Py -m PyInstaller --version 2>$null)
if ($have -ne $pin) { throw "PyInstaller $pin needed in .venv (found '$have'); rerun with -InstallPyInstaller" }

$Build = Join-Path $Repo 'packaging\build'
$Stage = Join-Path $Build 'stage'
$Dist = Join-Path $Repo 'packaging\dist'
New-Item -ItemType Directory -Force $Build, $Dist | Out-Null
Invoke-Native 'Stage bundle (manifest, artifacts, docs)' {
    & $Py (Join-Path $Repo 'packaging\launcher\stage_bundle.py') --out (Join-Path $Stage 'bundle') `
        --artifact "device=$DeviceArtifact" --artifact "bridge=$BridgeArtifact" --artifact "grid=$GridArtifact"
}
$Icon = Join-Path $Stage 'GENESIS.ico'
Invoke-Native 'Icon' { & $Py (Join-Path $Repo 'packaging\launcher\make_icon.py') $Icon }

# Song analysis (Song tab): bundled when its libraries load in this venv (docs/analysis.md).
$analysisArgs = @()
$ErrorActionPreference = 'Continue'     # basic_pitch prints harmless warnings on stderr
& $Py -c "import librosa, soundfile, onnxruntime, basic_pitch" 2>&1 | Out-Null
$probe = $LASTEXITCODE
$ErrorActionPreference = 'Stop'
if ($probe -eq 0) {
    $analysisArgs = @('--collect-submodules', 'librosa', '--collect-data', 'librosa', '--collect-data', 'basic_pitch',
        '--collect-submodules', 'basic_pitch', '--collect-all', 'onnxruntime', '--collect-all', '_soundfile_data',
        '--hidden-import', '_soundfile', '--collect-data', 'resampy')
    Write-Host '== Song analysis: bundled'
} else {
    Write-Warning 'Song analysis libraries do not load in this venv: GENESIS.exe will ship WITHOUT song analysis.'
}
$pyiArgs = @(
    '-m', 'PyInstaller', '--noconfirm', '--clean', '--onefile', '--windowed', '--name', 'GENESIS',
    '--icon', $Icon,
    '--paths', (Join-Path $Repo 'packaging\launcher'), '--paths', (Join-Path $Repo 'core'), '--paths', (Join-Path $Repo 'service'),
    '--add-data', "$(Join-Path $Stage 'bundle');bundle",
    '--collect-submodules', 'genesis_service', '--collect-submodules', 'genesis_core', '--collect-data', 'genesis_service',
    '--collect-submodules', 'uvicorn', '--hidden-import', 'mido.backends.rtmidi', '--hidden-import', 'rtmidi',
    '--exclude-module', 'pytest', '--exclude-module', 'hypothesis', '--exclude-module', 'PyInstaller',
    '--distpath', $Dist, '--workpath', (Join-Path $Build 'pyi'), '--specpath', $Build,
    (Join-Path $Repo 'packaging\launcher\entry.py')
)
$pyiArgs = @($pyiArgs[0..($pyiArgs.Count - 2)]) + $analysisArgs + @($pyiArgs[-1])   # entry script last
Invoke-Native 'PyInstaller' { & $Py @pyiArgs }

$Exe = Join-Path $Dist 'GENESIS.exe'
$sha = (Get-FileHash -Algorithm SHA256 -LiteralPath $Exe).Hash.ToLowerInvariant()
Write-Host ''
Write-Host "GENESIS.exe : $Exe ($((Get-Item $Exe).Length) bytes)"
Write-Host "SHA-256     : $sha"
Set-Content -LiteralPath "$Exe.sha256" -Value "$sha  GENESIS.exe" -Encoding ASCII

if (-not $SkipSelftest) {
    $out = Join-Path $Build 'selftest.json'
    Remove-Item -LiteralPath $out -ErrorAction SilentlyContinue
    $p = Start-Process -FilePath $Exe -ArgumentList '--selftest', '--selftest-out', "`"$out`"" -Wait -PassThru -WindowStyle Hidden
    if ($p.ExitCode -ne 0 -or -not (Test-Path $out)) { throw "selftest failed (exit $($p.ExitCode))" }
    $r = Get-Content -LiteralPath $out -Raw | ConvertFrom-Json
    Write-Host "Selftest    : exit 0, report $out"
    foreach ($c in $r.components) { Write-Host ("  {0,-7} {1}" -f $c.id, $(if ($c.bundled) { 'bundled' } else { 'NOT bundled' })) }
    foreach ($c in $r.checks) { Write-Host ("  [{0,-4}] {1,-30} {2}" -f $c.status, $c.label, $c.detail) }
}
