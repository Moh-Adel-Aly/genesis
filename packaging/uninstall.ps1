<#
.SYNOPSIS
  Remove the GENESIS files that install.ps1 put in place.

.DESCRIPTION
  No administrator rights needed. Refuses to run while Bitwig is running.
  Uses %LOCALAPPDATA%\GENESIS\install-record.json; without a record it falls back to the
  manifest destinations and only touches files whose SHA-256 equals the pinned hash.
  A file that changed since install (different hash) is left alone unless -Force.
  Nothing is deleted outright: removed files are moved to
  %LOCALAPPDATA%\GENESIS\backup\<timestamp>-uninstall\ so you can put them back.
  -RestoreBackup puts back the file that install.ps1 replaced (if it made a backup).
  -WhatIf / -DryRun shows the plan and changes nothing.

  Not touched (undo by hand if you want): Patchbay Device Folders entry, loopMIDI ports,
  the firewall rule (packaging\firewall.ps1 -Remove), the Python venv, a saved API key
  (python -m genesis_service --forget-key), your Bitwig projects and the backup folder.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File packaging\uninstall.ps1 -DryRun
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$Manifest = '',
    [string[]]$Component = @(),
    [switch]$RestoreBackup,
    [switch]$Force,
    [switch]$DryRun,
    [string]$RepoRoot = '',
    [string]$DeviceRoot = '',
    [string]$ExtensionsDir = '',
    [string]$BitwigDir = '',
    [string]$StateDir = ''
)
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'GenesisPackaging.psm1') -Force
if (-not $Manifest) { $Manifest = Join-Path $PSScriptRoot 'manifest.json' }
if ($DryRun) { $WhatIfPreference = $true }
$dry = [bool]$WhatIfPreference

$m = Read-GenesisManifest $Manifest
$ctx = New-GenesisContext -Manifest $m -RepoRoot $RepoRoot -DeviceRoot $DeviceRoot -ExtensionsDir $ExtensionsDir `
    -BitwigDir $BitwigDir -StateDir $StateDir
Write-Host "GENESIS uninstall$(if ($dry) { '  [DRY RUN: nothing will be changed]' })"

$running = Get-GenesisBitwigProcess $m.host.bitwig.processPattern
if ($running) {
    Write-Host "Bitwig is running ($(($running | ForEach-Object { "$($_.ProcessName)#$($_.Id)" }) -join ', ')). Quit Bitwig first, then run this again." -ForegroundColor Red
    exit 2
}

$record = Read-GenesisInstallRecord $ctx.StateDir
$targets = @()
if ($record) {
    foreach ($f in $record.files) {
        $targets += [pscustomobject]@{ Id = $f.id; Path = $f.destination; Sha256 = $f.sha256; Backup = $f.backup }
    }
} else {
    Write-Host 'No install record: using manifest destinations (only files matching the pinned hash).' -ForegroundColor Yellow
    foreach ($c in $m.components) {
        $targets += [pscustomobject]@{ Id = $c.id; Path = (Expand-GenesisPath $c.destination $ctx); Sha256 = $c.sha256; Backup = $null }
    }
}
if ($Component.Count) { $targets = @($targets | Where-Object { $Component -contains $_.Id }) }

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$moveRoot = Join-Path $ctx.StateDir "backup\$stamp-uninstall"
$done = @()
$problems = 0
foreach ($t in $targets) {
    if (-not (Test-Path -LiteralPath $t.Path)) {
        Write-Host ('absent   {0,-8} {1}' -f $t.Id, $t.Path)
        $done += $t.Id
        continue
    }
    $h = Get-GenesisSha256 $t.Path
    if ((-not $t.Sha256 -or $h -ne $t.Sha256) -and -not $Force) {
        Write-Host ('changed  {0,-8} {1} (hash {2} is not the installed one; use -Force to remove anyway)' -f $t.Id, $t.Path, $h) -ForegroundColor Yellow
        $problems++
        continue
    }
    if ($PSCmdlet.ShouldProcess($t.Path, "move to $moveRoot")) {
        $dir = Join-Path $moveRoot $t.Id
        New-Item -ItemType Directory -Force $dir | Out-Null
        Move-Item -LiteralPath $t.Path -Destination (Join-Path $dir (Split-Path -Leaf $t.Path)) -Force
        Write-Host ('removed  {0,-8} {1} (kept in {2})' -f $t.Id, $t.Path, $dir) -ForegroundColor Green
    }
    if ($RestoreBackup -and $t.Backup) {
        if (-not (Test-Path -LiteralPath $t.Backup)) {
            Write-Host "backup missing: $($t.Backup)" -ForegroundColor Yellow
            $problems++
        } elseif ($PSCmdlet.ShouldProcess($t.Path, "restore $($t.Backup)")) {
            Copy-Item -LiteralPath $t.Backup -Destination $t.Path -Force
            if ((Get-GenesisSha256 $t.Path) -ne (Get-GenesisSha256 $t.Backup)) { throw "Restore of $($t.Path) failed verification" }
            Write-Host "restored $($t.Path) from $($t.Backup)" -ForegroundColor Green
        }
    }
    $done += $t.Id
}

if ($record -and -not $dry) {
    $left = @($record.files | Where-Object { $done -notcontains $_.id })
    $recPath = Join-Path $ctx.StateDir 'install-record.json'
    if ($left.Count) {
        $record.files = $left
        Write-GenesisInstallRecord $ctx.StateDir $record
    } elseif (Test-Path -LiteralPath $recPath) {
        Move-Item -LiteralPath $recPath -Destination (Join-Path (New-Item -ItemType Directory -Force $moveRoot).FullName 'install-record.json') -Force
    }
}
Write-Host ''
Write-Host 'Left in place on purpose: Patchbay Device Folders entry, loopMIDI ports, firewall rule'
Write-Host '(packaging\firewall.ps1 -Remove), Python venv, saved API key (python -m genesis_service --forget-key),'
Write-Host "backups in $(Join-Path $ctx.StateDir 'backup'). Restart Bitwig through Patchbay afterwards."
if ($dry) { Write-Host 'Dry run finished: nothing was changed.' }
if ($problems) { exit 1 } else { exit 0 }
