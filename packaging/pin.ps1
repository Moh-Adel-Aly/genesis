<#
.SYNOPSIS
  Record the SHA-256 and size of the artifacts you built into packaging\manifest.json.

.DESCRIPTION
  Run after building (this script builds nothing):
    host\nitro\build-genesis.ps1        -> GENESIS.bwdevice
    host\extension\build.ps1            -> host\extension\build\GENESIS Bridge.bwextension
    host\nitro\build-genesis-grid.ps1   -> GENESIS Grid.bwmodule (optional)
  Each component's "source" in the manifest is where install.ps1 takes it from. The
  device and Grid sources live in packaging\dist\ (git-ignored). If a builder wrote its
  artifact elsewhere, pass -Import id=path: the file is copied to the component's source
  path first. Only writes the manifest (and the imported copies). -WhatIf / -DryRun shows
  what would change.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File packaging\pin.ps1 -Import "device=C:\BML-devices\genesis\GENESIS.bwdevice"
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File packaging\pin.ps1 -DryRun
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$Manifest = '',
    [string[]]$Import = @(),
    [string[]]$Component = @(),
    [switch]$DryRun,
    [string]$RepoRoot = ''
)
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'GenesisPackaging.psm1') -Force
if (-not $Manifest) { $Manifest = Join-Path $PSScriptRoot 'manifest.json' }
if ($DryRun) { $WhatIfPreference = $true }

$m = Read-GenesisManifest $Manifest
$ctx = New-GenesisContext -Manifest $m -RepoRoot $RepoRoot

$imports = @{}
foreach ($i in $Import) {
    $id, $path = $i -split '=', 2
    if (-not $path) { throw "-Import wants id=path, got '$i'" }
    $imports[$id] = $path
}
$changed = $false
foreach ($c in $m.components) {
    if ($Component.Count -and ($Component -notcontains $c.id) -and -not $imports.ContainsKey($c.id)) { continue }
    $src = Expand-GenesisPath $c.source $ctx
    if ($imports.ContainsKey($c.id)) {
        $from = $imports[$c.id]
        if (-not (Test-Path -LiteralPath $from)) { throw "$($c.id): import file not found: $from" }
        if ($PSCmdlet.ShouldProcess($src, "import $from")) {
            New-Item -ItemType Directory -Force (Split-Path -Parent $src) | Out-Null
            Copy-Item -LiteralPath $from -Destination $src -Force
            if ((Get-GenesisSha256 $src) -ne (Get-GenesisSha256 $from)) { throw "$($c.id): import copy differs" }
        } else {
            $src = $from  # dry run: report the hash of the file that would be imported
        }
    }
    if (-not (Test-Path -LiteralPath $src)) {
        Write-Host ('{0,-8} not built ({1}); produced by {2}' -f $c.id, $src, $c.producedBy) -ForegroundColor Yellow
        continue
    }
    $h = Get-GenesisSha256 $src
    $size = (Get-Item -LiteralPath $src).Length
    if ($c.sha256 -eq $h) { Write-Host ('{0,-8} unchanged {1}' -f $c.id, $h); continue }
    Write-Host ('{0,-8} {1} -> {2} ({3} bytes)' -f $c.id, $(if ($c.sha256) { $c.sha256 } else { '(unpinned)' }), $h, $size)
    $c.sha256 = $h
    $c.size = $size
    $changed = $true
}
if ($changed -and $PSCmdlet.ShouldProcess($Manifest, 'write pinned hashes')) {
    $json = $m | ConvertTo-Json -Depth 10
    [IO.File]::WriteAllText($Manifest, $json + "`r`n", (New-Object Text.UTF8Encoding($false)))
    Write-Host "Manifest updated: $Manifest"
}
exit 0
