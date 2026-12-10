<#
.SYNOPSIS
  Install the pinned GENESIS artifacts (device, bridge extension, optional Grid module).

.DESCRIPTION
  No administrator rights needed. Steps:
    1. Refuses to run while any Bitwig process is running (pattern from the manifest).
    2. Checks prerequisites (Bitwig 6.1.7 exact jar hashes, Patchbay, Framework: Nitro
       Devices, Python venv; loopMIDI is not needed). FAIL stops the install; WARN is reported.
    3. Checks every selected artifact against the SHA-256 pinned in the manifest
       (packaging\pin.ps1 records them). Unpinned or mismatching artifacts stop the
       install before anything is copied.
    4. Copies each artifact next to its destination, verifies the hash, then renames it
       into place. A different file already at the destination is backed up first to
       %LOCALAPPDATA%\GENESIS\backup\<timestamp>\. Identical files are left alone.
    5. Records what it did in %LOCALAPPDATA%\GENESIS\install-record.json (uninstall.ps1 uses it).
  It never touches Patchbay settings, Bitwig settings, loopMIDI or the firewall.
  -WhatIf or -DryRun shows the plan and changes nothing.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File packaging\install.ps1 -DryRun
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File packaging\install.ps1 -Component device,bridge
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$Manifest = '',
    [string[]]$Component = @(),
    [switch]$DryRun,
    [switch]$SkipPrerequisites,
    [string]$RepoRoot = '',
    [string]$DeviceRoot = '',
    [string]$ExtensionsDir = '',
    [string]$BitwigDir = '',
    [string]$PatchbayDir = '',
    [string]$PatchbayStateDir = '',
    [string]$StateDir = ''
)
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'GenesisPackaging.psm1') -Force
if (-not $Manifest) { $Manifest = Join-Path $PSScriptRoot 'manifest.json' }
if ($DryRun) { $WhatIfPreference = $true }
$dry = [bool]$WhatIfPreference

$m = Read-GenesisManifest $Manifest
$ctx = New-GenesisContext -Manifest $m -RepoRoot $RepoRoot -DeviceRoot $DeviceRoot -ExtensionsDir $ExtensionsDir `
    -BitwigDir $BitwigDir -PatchbayDir $PatchbayDir -PatchbayStateDir $PatchbayStateDir -StateDir $StateDir

Write-Host "GENESIS install $($m.package.version)$(if ($dry) { '  [DRY RUN: nothing will be changed]' })"

$running = Get-GenesisBitwigProcess $m.host.bitwig.processPattern
if ($running) {
    Write-Host "Bitwig is running ($(($running | ForEach-Object { "$($_.ProcessName)#$($_.Id)" }) -join ', ')). Quit Bitwig first, then run this again." -ForegroundColor Red
    exit 2
}
if (Test-GenesisElevated) {
    Write-Host 'Note: running as administrator is not needed. Files will still go to the per-user locations below.' -ForegroundColor Yellow
}

if ($SkipPrerequisites) {
    Write-Host 'Prerequisite checks skipped (-SkipPrerequisites).' -ForegroundColor Yellow
} else {
    $checks = Test-GenesisPrerequisites -Manifest $m -Ctx $ctx
    Write-GenesisChecks $checks
    if ($checks | Where-Object { $_.Status -eq 'FAIL' }) {
        Write-Host 'Prerequisites failed: nothing installed. See docs/troubleshooting.md.' -ForegroundColor Red
        exit 1
    }
}

# ---- plan (all checks before the first copy)
$known = @($m.components | ForEach-Object { $_.id })
foreach ($c in $Component) { if ($known -notcontains $c) { throw "Unknown component '$c' (known: $($known -join ', '))" } }
$plan = @()
$errors = @()
foreach ($c in $m.components) {
    if ($Component.Count -and ($Component -notcontains $c.id)) { continue }
    $src = Expand-GenesisPath $c.source $ctx
    $dst = Expand-GenesisPath $c.destination $ctx
    if (-not (Test-Path -LiteralPath $src)) {
        $msg = "$($c.id): artifact not found at $src (build it with $($c.producedBy), then run packaging\pin.ps1)"
        if ($c.required -or $Component -contains $c.id) { $errors += $msg } else { Write-Host "skip   $msg" -ForegroundColor Yellow }
        continue
    }
    if (-not $c.sha256) { $errors += "$($c.id): not pinned in the manifest (run packaging\pin.ps1 after building)"; continue }
    $h = Get-GenesisSha256 $src
    if ($h -ne $c.sha256) { $errors += "$($c.id): $src has SHA-256 $h, manifest pins $($c.sha256)"; continue }
    $action = 'copy'
    $existing = $null
    if (Test-Path -LiteralPath $dst) {
        $existing = Get-GenesisSha256 $dst
        $action = if ($existing -eq $h) { 'up-to-date' } else { 'replace' }
    }
    $plan += [pscustomobject]@{ Id = $c.id; Name = $c.name; Source = $src; Destination = $dst; Sha256 = $h;
                                Action = $action; Existing = $existing }
}
if ($errors) {
    $errors | ForEach-Object { Write-Host "error  $_" -ForegroundColor Red }
    Write-Host 'Nothing installed.' -ForegroundColor Red
    exit 1
}
if (-not $plan) { Write-Host 'Nothing to install.'; exit 0 }
foreach ($p in $plan) { Write-Host ('{0,-11} {1,-8} -> {2}' -f $p.Action, $p.Id, $p.Destination) }

# ---- execute
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backupRoot = Join-Path $ctx.StateDir "backup\$stamp"
$record = Read-GenesisInstallRecord $ctx.StateDir
$entries = @{}
if ($record) { foreach ($f in $record.files) { $entries[$f.id] = $f } }
$changed = $false
foreach ($p in $plan) {
    if ($p.Action -eq 'up-to-date') {
        if (-not $entries.ContainsKey($p.Id)) {
            $entries[$p.Id] = [pscustomobject]@{ id = $p.Id; destination = $p.Destination; sha256 = $p.Sha256; backup = $null
                                                 installedAt = (Get-Date).ToString('o') }
            $changed = $true
        }
        continue
    }
    if (-not $PSCmdlet.ShouldProcess($p.Destination, "$($p.Action) $($p.Name)")) { continue }
    $dir = Split-Path -Parent $p.Destination
    New-Item -ItemType Directory -Force $dir | Out-Null
    $backup = $null
    if ($p.Action -eq 'replace') {
        $bdir = Join-Path $backupRoot $p.Id
        New-Item -ItemType Directory -Force $bdir | Out-Null
        $backup = Join-Path $bdir (Split-Path -Leaf $p.Destination)
        Copy-Item -LiteralPath $p.Destination -Destination $backup -Force
        if ((Get-GenesisSha256 $backup) -ne $p.Existing) { throw "Backup of $($p.Destination) failed verification" }
        Write-Host "backup $($p.Destination) -> $backup"
    }
    $tmp = "$($p.Destination).genesis-tmp"
    Copy-Item -LiteralPath $p.Source -Destination $tmp -Force
    if ((Get-GenesisSha256 $tmp) -ne $p.Sha256) { Remove-Item -LiteralPath $tmp -Force; throw "Copy of $($p.Source) failed verification" }
    Move-Item -LiteralPath $tmp -Destination $p.Destination -Force
    if ((Get-GenesisSha256 $p.Destination) -ne $p.Sha256) { throw "$($p.Destination) failed verification after install" }
    # keep the oldest backup of a file GENESIS did not install itself
    $prevBackup = if ($entries.ContainsKey($p.Id)) { $entries[$p.Id].backup } else { $null }
    $entries[$p.Id] = [pscustomobject]@{ id = $p.Id; destination = $p.Destination; sha256 = $p.Sha256
                                         backup = $(if ($prevBackup) { $prevBackup } else { $backup })
                                         installedAt = (Get-Date).ToString('o') }
    $changed = $true
    Write-Host "ok     $($p.Id) installed, SHA-256 $($p.Sha256)" -ForegroundColor Green
}
if ($changed -and -not $dry) {
    Write-GenesisInstallRecord $ctx.StateDir ([pscustomobject]@{
        package = $m.package.name; version = $m.package.version
        manifestSha256 = (Get-GenesisSha256 $Manifest); updatedAt = (Get-Date).ToString('o')
        files = @($entries.Values | Sort-Object id) })
}
if ($dry) { Write-Host 'Dry run finished: nothing was changed.'; exit 0 }
Write-Host ''
Write-Host 'Next: start Bitwig through Patchbay (Load) so the device is registered; the extension appears under'
Write-Host 'Settings > Controllers. Then run packaging\verify.ps1. Setup guide: docs/setup.md'
exit 0
