<#
.SYNOPSIS
  Build a GENESIS controller extension (.bwextension) against the local Bitwig API.
  Default: the production "GENESIS Bridge" (genesis-bridge). -Project genesis-bank-bridge
  rebuilds the host-tested Spike B bank bridge.

.DESCRIPTION
  Compiles host/extension/<Project> with javac --release 21 against
  the Controller API classes inside the installed bitwig.jar (com.bitwig.extension.*).
  It then packs a jar with META-INF/services/com.bitwig.extension.ExtensionDefinition,
  the layout of the .bwextension files Bitwig ships in resources\Extensions.
  It writes the result to host/extension/build and to the scratchpad. It does NOT install
  anything into Documents\Bitwig Studio\Extensions.
#>
[CmdletBinding()]
param(
    [string]$BitwigDir = 'C:\Program Files\Bitwig Studio',
    [string]$Jdk = '',
    [string]$Scratch = 'C:\Users\Senchi\AppData\Local\Temp\claude\s\597758912414\scratchpad',
    [ValidateSet('genesis-bridge', 'genesis-bank-bridge')]
    [string]$Project = 'genesis-bridge'
)
$ErrorActionPreference = 'Stop'
if (-not $Jdk) {
    $Jdk = (Get-ChildItem 'C:\Program Files\Eclipse Adoptium\jdk-*' -Directory |
            Sort-Object FullName -Descending | Select-Object -First 1).FullName
}
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Names = @{ 'genesis-bridge' = 'GENESIS Bridge.bwextension'; 'genesis-bank-bridge' = 'GENESIS Bank Bridge.bwextension' }
$Name = $Names[$Project]
$ProjectDir = Join-Path $Here $Project

$Out = Join-Path $Here 'build'
$Classes = Join-Path $Out ('classes-' + $Project)
$Api = Join-Path $BitwigDir 'bin\bitwig.jar'

if (Test-Path $Classes) { Remove-Item -Recurse -Force $Classes }
New-Item -ItemType Directory -Force $Classes | Out-Null
$sources = Get-ChildItem -Recurse -File (Join-Path $ProjectDir 'src') -Filter *.java | ForEach-Object FullName
& (Join-Path $Jdk 'bin\javac.exe') --release 21 -Xlint:all -Werror -cp $Api -d $Classes @sources
if ($LASTEXITCODE -ne 0) { throw 'javac failed' }
Copy-Item -Recurse -Force (Join-Path $ProjectDir 'resources\META-INF') $Classes

$Artifact = Join-Path $Out $Name
if (Test-Path $Artifact) { Remove-Item -Force $Artifact }
# --date pins entry timestamps so rebuilds are byte-identical.
& (Join-Path $Jdk 'bin\jar.exe') --create --file $Artifact --date 2026-12-10T00:00:00Z -C $Classes .
if ($LASTEXITCODE -ne 0) { throw 'jar failed' }

$ScratchOut = Join-Path $Scratch 'extension'
New-Item -ItemType Directory -Force $ScratchOut | Out-Null
Copy-Item -Force $Artifact (Join-Path $ScratchOut $Name)
$sha = (Get-FileHash -Algorithm SHA256 -LiteralPath $Artifact).Hash.ToLowerInvariant()
Write-Host "API jar          : $Api ($((Get-FileHash -Algorithm SHA256 -LiteralPath $Api).Hash.ToLowerInvariant()))"
Write-Host "javac            : $Jdk (--release 21)"
Write-Host "Artifact         : $Artifact"
Write-Host "Scratch copy     : $(Join-Path $ScratchOut $Name)"
Write-Host "Artifact SHA-256 : $sha"
Write-Host 'Install          : NOT installed. Copy to Documents\Bitwig Studio\Extensions manually (coordinator).'
