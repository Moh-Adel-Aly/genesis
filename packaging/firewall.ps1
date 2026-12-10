<#
.SYNOPSIS
  Print (default) or, with -Apply, create the inbound firewall BLOCK rule for TCP 58017.

.DESCRIPTION
  Why: Bitwig's RemoteSocket, which the GENESIS Bridge extension must use, listens
  on all network interfaces (port 58017, process BitwigStudioApp) and has no option to
  bind to localhost only (docs/host-matrix.md 6.5). This rule stops other computers
  from reaching it. GENESIS tools connect from this PC through 127.0.0.1; Windows Firewall
  rules do not filter loopback connections, so the bridge keeps working locally (check
  with packaging\verify.ps1 and a short tests\host\bridge_query.py Q afterwards).
  Block rules win over allow rules, so this also overrides an "Allow" you may have
  clicked in the Windows network prompt for Bitwig.

  Normal path: GENESIS.exe adds the same rule during Install / Update (or with its
  "Add firewall rule" button) after the user clicks Yes on the Windows UAC prompt.
  This script is the advanced path and creates the identical rule: name
  "GENESIS - block inbound TCP 58017", inbound, block, TCP, local port 58017, all profiles,
  any program.

  Default: prints the exact command and changes nothing. -Apply (re)creates the rule
  (deletes a rule with exactly that name first, never touches others) and needs an
  administrator PowerShell: run it yourself ("Run as administrator"); no other
  GENESIS script needs admin. -Remove prints (or with -Apply runs) the removal.
  -BitwigOnly limits the rule to BitwigStudioApp.exe (not what GENESIS.exe creates).
  -AnyProgram is accepted for compatibility (it is now the default).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File packaging\firewall.ps1
.EXAMPLE
  # in an administrator PowerShell:
  powershell -ExecutionPolicy Bypass -File packaging\firewall.ps1 -Apply
#>
[CmdletBinding()]
param(
    [switch]$Apply,
    [switch]$Remove,
    [switch]$AnyProgram,
    [switch]$BitwigOnly,
    [string]$Manifest = '',
    [string]$BitwigDir = ''
)
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'GenesisPackaging.psm1') -Force
if (-not $Manifest) { $Manifest = Join-Path $PSScriptRoot 'manifest.json' }
$m = Read-GenesisManifest $Manifest
$ctx = New-GenesisContext -Manifest $m -BitwigDir $BitwigDir
$name = $m.host.firewallRuleName
$port = [int]$m.host.bridgePort
$program = Expand-GenesisPath $m.host.bitwig.firewallProgram $ctx

if ($Remove) {
    $cmd = "Remove-NetFirewallRule -DisplayName '$name'"
} else {
    $cmd = "New-NetFirewallRule -DisplayName '$name' -Direction Inbound -Action Block -Protocol TCP -LocalPort $port -Profile Any"
    if ($BitwigOnly) { $cmd += " -Program '$program'" }
    $cmd += " -Description 'GENESIS: Bitwig RemoteSocket listens on all interfaces; block remote access (docs/host-matrix.md 6.5)'"
}

$existing = $null
try { $existing = Get-NetFirewallRule -DisplayName $name -ErrorAction Stop } catch { $existing = $null }
Write-Host "Rule '$name': $(if ($existing) { 'present' } else { 'absent' })"
if (-not $Remove -and $BitwigOnly -and -not (Test-Path -LiteralPath $program)) {
    Write-Host "Warning: $program not found; check -BitwigDir or drop -BitwigOnly." -ForegroundColor Yellow
}

if (-not $Apply) {
    Write-Host ''
    Write-Host 'Nothing changed. To apply, open PowerShell with "Run as administrator" and run either:'
    Write-Host "  powershell -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Apply$(if ($Remove) { ' -Remove' })$(if ($BitwigOnly) { ' -BitwigOnly' })"
    Write-Host 'or this command directly:'
    Write-Host "  $cmd"
    exit 0
}

if (-not (Test-GenesisElevated)) {
    Write-Host 'Not elevated: -Apply needs an administrator PowerShell. Nothing changed.' -ForegroundColor Red
    exit 1
}
if ($Remove) {
    if (-not $existing) { Write-Host 'Nothing to remove.'; exit 0 }
    Remove-NetFirewallRule -DisplayName $name
    Write-Host 'Rule removed.' -ForegroundColor Green
    exit 0
}
if ($existing) { Remove-NetFirewallRule -DisplayName $name; Write-Host 'Replacing the existing GENESIS rule (same name only).' }
$params = @{ DisplayName = $name; Direction = 'Inbound'; Action = 'Block'; Protocol = 'TCP'; LocalPort = $port
             Profile = 'Any'; Description = 'GENESIS: Bitwig RemoteSocket listens on all interfaces; block remote access (docs/host-matrix.md 6.5)' }
if ($BitwigOnly) { $params.Program = $program }
New-NetFirewallRule @params | Out-Null
Write-Host 'Rule created.' -ForegroundColor Green
exit 0
