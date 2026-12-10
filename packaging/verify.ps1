<#
.SYNOPSIS
  Check a GENESIS installation without changing anything (safe while Bitwig runs).

.DESCRIPTION
  Reports:
    - prerequisites: Bitwig 6.1.7 exact (jar hashes), Patchbay + its Bitwig path,
      Framework: Nitro Devices (version, enabled, device folder registered), loopMIDI
      (reported only, not needed), Python venv imports;
    - each installed artifact against the SHA-256 pinned in the manifest;
    - where the companion would find the Anthropic API key: env / .env /
      saved on this PC / missing (will prompt on first start). The key itself is never
      read out or printed;
    - whether the inbound firewall block rule for TCP 58017 exists;
    - whether Bitwig is running (information only).
  Exit code 0 when nothing is FAIL, 1 otherwise.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File packaging\verify.ps1
#>
[CmdletBinding()]
param(
    [string]$Manifest = '',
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

$m = Read-GenesisManifest $Manifest
$ctx = New-GenesisContext -Manifest $m -RepoRoot $RepoRoot -DeviceRoot $DeviceRoot -ExtensionsDir $ExtensionsDir `
    -BitwigDir $BitwigDir -PatchbayDir $PatchbayDir -PatchbayStateDir $PatchbayStateDir -StateDir $StateDir

Write-Host "GENESIS verify $($m.package.version)"
$checks = @(Test-GenesisPrerequisites -Manifest $m -Ctx $ctx -IncludeApiKey -IncludeFirewall)

foreach ($c in $m.components) {
    $dst = Expand-GenesisPath $c.destination $ctx
    $label = "Installed: $($c.name)"
    if (-not (Test-Path -LiteralPath $dst)) {
        $st = if ($c.required) { 'FAIL' } else { 'INFO' }
        $checks += New-GenesisCheck $label $st "not installed ($dst)"
        continue
    }
    $h = Get-GenesisSha256 $dst
    if (-not $c.sha256) {
        $checks += New-GenesisCheck $label 'WARN' "present, but the manifest has no pinned hash to compare (SHA-256 $h)"
    } elseif ($h -eq $c.sha256) {
        $checks += New-GenesisCheck $label 'OK' "$dst (hash matches manifest)"
    } else {
        $checks += New-GenesisCheck $label 'FAIL' "$dst has SHA-256 $h, manifest pins $($c.sha256): reinstall or re-pin"
    }
}

# Other builds of the same device in scanned folders confuse the registrar (one build per UUID).
if (Test-Path -LiteralPath $ctx.DeviceRoot) {
    $extra = @(Get-ChildItem -LiteralPath $ctx.DeviceRoot -File -Recurse -Include 'GENESIS*.bwdevice', 'GENESIS*.bwmodule' |
        Where-Object { $p = $_.FullName; -not ($m.components | Where-Object { (Expand-GenesisPath $_.destination $ctx) -ieq $p }) })
    if ($extra) {
        $checks += New-GenesisCheck 'Other GENESIS files in device folder' 'INFO' (($extra | ForEach-Object { $_.Name }) -join ', ')
    }
}

$running = Get-GenesisBitwigProcess $m.host.bitwig.processPattern
$checks += New-GenesisCheck 'Bitwig running' 'INFO' $(if ($running) { ($running | ForEach-Object { $_.ProcessName } | Sort-Object -Unique) -join ', ' } else { 'no' })

Write-GenesisChecks $checks
$fail = @($checks | Where-Object { $_.Status -eq 'FAIL' }).Count
$warn = @($checks | Where-Object { $_.Status -eq 'WARN' }).Count
Write-Host "$fail FAIL, $warn WARN"
if ($fail) { exit 1 } else { exit 0 }
