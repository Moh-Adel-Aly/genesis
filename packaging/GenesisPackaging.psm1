# Shared helpers for packaging\install.ps1, uninstall.ps1, verify.ps1, pin.ps1, firewall.ps1.
# Windows PowerShell 5.1 compatible. Read-only except where a caller asks for a change.
Set-StrictMode -Version 2.0

function Get-GenesisRepoRoot {
    (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
}

function Read-GenesisManifest([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { throw "Manifest not found: $Path" }
    $m = Get-Content -LiteralPath $Path -Raw | ConvertFrom-Json
    if ($m.schema -ne 'genesis-install-manifest/1') { throw "Unknown manifest schema '$($m.schema)' in $Path" }
    $m
}

function New-GenesisContext {
    <# Token values for {RepoRoot} {Documents} {LocalAppData} {DeviceRoot} {ExtensionsDir} {BitwigDir}. #>
    param($Manifest, [string]$RepoRoot, [string]$DeviceRoot, [string]$ExtensionsDir, [string]$BitwigDir,
          [string]$PatchbayDir, [string]$PatchbayStateDir, [string]$StateDir)
    # MyDocuments follows OneDrive / folder redirection; %USERPROFILE%\Documents may not.
    $docs = [Environment]::GetFolderPath('MyDocuments')
    $ctx = @{
        RepoRoot     = $(if ($RepoRoot) { $RepoRoot } else { Get-GenesisRepoRoot })
        Documents    = $docs
        LocalAppData = $env:LOCALAPPDATA
    }
    $ctx.BitwigDir = $(if ($BitwigDir) { $BitwigDir } else { $Manifest.host.bitwig.installDir })
    $ctx.DeviceRoot = $(if ($DeviceRoot) { $DeviceRoot } else { 'C:\BML-devices\genesis' })
    $ctx.ExtensionsDir = $(if ($ExtensionsDir) { $ExtensionsDir } else { Join-Path $docs 'Bitwig Studio\Extensions' })
    $ctx.PatchbayDir = $(if ($PatchbayDir) { $PatchbayDir } else { $Manifest.host.patchbay.installDir })
    $ctx.PatchbayStateDir = $(if ($PatchbayStateDir) { $PatchbayStateDir } else { Expand-GenesisPath $Manifest.host.patchbay.stateDir $ctx })
    $ctx.StateDir = $(if ($StateDir) { $StateDir } else { Join-Path $env:LOCALAPPDATA 'GENESIS' })
    $ctx
}

function Expand-GenesisPath([string]$Template, [hashtable]$Ctx) {
    $out = $Template
    foreach ($k in @('RepoRoot', 'Documents', 'LocalAppData', 'DeviceRoot', 'ExtensionsDir', 'BitwigDir')) {
        if ($Ctx.ContainsKey($k) -and $null -ne $Ctx[$k]) { $out = $out.Replace("{$k}", [string]$Ctx[$k]) }
    }
    if ($out -match '\{[A-Za-z]+\}') { throw "Unresolved token in path '$Template'" }
    $out
}

function Get-GenesisSha256([string]$Path) {
    # .NET directly: Get-FileHash misbehaves under -WhatIf in Windows PowerShell 5.1.
    $full = (Resolve-Path -LiteralPath $Path).ProviderPath
    $sha = [Security.Cryptography.SHA256]::Create()
    $fs = New-Object IO.FileStream($full, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::ReadWrite)
    try { -join ($sha.ComputeHash($fs) | ForEach-Object { $_.ToString('x2') }) } finally { $fs.Dispose(); $sha.Dispose() }
}

function Get-GenesisBitwigProcess([string]$Pattern) {
    @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -match $Pattern })
}

function Test-GenesisElevated {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    (New-Object Security.Principal.WindowsPrincipal($id)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function New-GenesisCheck([string]$Check, [string]$Status, [string]$Detail) {
    [pscustomobject]@{ Check = $Check; Status = $Status; Detail = $Detail }
}

function Get-GenesisApiKeySource {
    <# Where the companion would find the Anthropic key. Reports the source only, never the value. #>
    param($Manifest, [hashtable]$Ctx)
    $k = $Manifest.host.apiKey
    if ([Environment]::GetEnvironmentVariable($k.envVar)) { return 'env' }
    $dotenv = Expand-GenesisPath $k.dotenv $Ctx
    if (Test-Path -LiteralPath $dotenv) {
        $rx = '^\s*(export\s+)?' + [regex]::Escape($k.envVar) + '\s*=\s*(.*)$'
        foreach ($line in [IO.File]::ReadAllLines($dotenv)) {
            $m = [regex]::Match($line, $rx)
            if ($m.Success) {
                $v = $m.Groups[2].Value.Trim().Trim('"').Trim("'").Trim()
                if ($v.Length -gt 0) { return '.env' }
            }
        }
    }
    # cmdkey prints target names only, never secrets.
    $list = & cmdkey.exe "/list:$($k.credentialTarget)" 2>$null
    # A hit is a 'Target: ...target=<name>' line; the 'no entries' message also echoes the name.
    if ($list -and (($list | Out-String) -match ('(?mi)target=' + [regex]::Escape($k.credentialTarget) + '\s*\r?$'))) { return 'saved on this PC' }
    'missing (will prompt on first start)'
}

function Test-GenesisPrerequisites {
    <# Returns check objects. Status: OK | WARN | FAIL | INFO. Read-only. #>
    param($Manifest, [hashtable]$Ctx, [switch]$IncludeApiKey, [switch]$IncludeFirewall)
    $checks = New-Object System.Collections.Generic.List[object]
    $h = $Manifest.host

    # Bitwig: exact build by jar hashes.
    $bw = $Ctx.BitwigDir
    if (-not (Test-Path -LiteralPath $bw)) {
        $checks.Add((New-GenesisCheck 'Bitwig Studio' 'FAIL' "not found at $bw"))
    } else {
        $bad = @()
        foreach ($f in $h.bitwig.files) {
            $p = Join-Path $bw $f.path
            if (-not (Test-Path -LiteralPath $p)) { $bad += "$($f.path) missing"; continue }
            if ((Get-GenesisSha256 $p) -ne $f.sha256) { $bad += "$($f.path) hash differs" }
        }
        if ($bad) {
            $checks.Add((New-GenesisCheck 'Bitwig Studio' 'FAIL' "not Bitwig $($h.bitwig.version) (exact build required): $($bad -join '; ')"))
        } else {
            $checks.Add((New-GenesisCheck 'Bitwig Studio' 'OK' "$($h.bitwig.version) at $bw (jar hashes match)"))
        }
    }

    # Patchbay.
    $pb = $Ctx.PatchbayDir
    $launcher = Join-Path $pb $h.patchbay.launcher
    if (-not (Test-Path -LiteralPath $launcher)) {
        $checks.Add((New-GenesisCheck 'Patchbay' 'FAIL' "no $($h.patchbay.launcher) in $pb"))
    } else {
        $info = Join-Path $pb 'BUILD-INFO.json'
        $ver = $null
        if (Test-Path -LiteralPath $info) {
            $loader = (Get-Content -LiteralPath $info -Raw | ConvertFrom-Json).loader
            if ($loader -match 'BML-(.+?)-core\.zip') { $ver = $Matches[1] }
        }
        if ($ver -eq $h.patchbay.version) {
            $checks.Add((New-GenesisCheck 'Patchbay' 'OK' "$ver at $pb"))
        } else {
            $checks.Add((New-GenesisCheck 'Patchbay' 'WARN' "found at $pb, version '$ver' (tested: $($h.patchbay.version))"))
        }
        $props = Join-Path $Ctx.PatchbayStateDir 'bml.properties'
        $exe = Join-Path $bw 'Bitwig Studio.exe'
        if (Test-Path -LiteralPath $props) {
            $line = Select-String -LiteralPath $props -Pattern '^bitwig\.executable=(.*)$' | Select-Object -First 1
            $set = if ($line) { $line.Matches[0].Groups[1].Value.Replace('\:', ':').Replace('\\', '\') } else { '' }
            if ($set -and ($set -ieq $exe)) {
                $checks.Add((New-GenesisCheck 'Patchbay -> Bitwig path' 'OK' $set))
            } else {
                $checks.Add((New-GenesisCheck 'Patchbay -> Bitwig path' 'WARN' "Patchbay Settings point to '$set', expected '$exe'"))
            }
        } else {
            $checks.Add((New-GenesisCheck 'Patchbay -> Bitwig path' 'WARN' 'Patchbay never started on this account (no bml.properties). Open Patchbay once and set the Bitwig path.'))
        }
    }

    # Framework: Nitro Devices.
    $fw = $h.patchbay.nitroDevicesFramework
    $modJson = Join-Path $pb "mods\$($fw.id)\mod.json"
    if (-not (Test-Path -LiteralPath $modJson)) {
        $checks.Add((New-GenesisCheck $fw.name 'FAIL' "not found ($modJson)"))
    } else {
        $fv = (Get-Content -LiteralPath $modJson -Raw | ConvertFrom-Json).mod.version
        $st = if ($fv -eq $fw.version) { 'OK' } else { 'WARN' }
        $checks.Add((New-GenesisCheck $fw.name $st "version $fv (tested: $($fw.version))"))
        $enabled = Join-Path $Ctx.PatchbayStateDir 'enabled-mods.properties'
        if (Test-Path -LiteralPath $enabled) {
            $on = Select-String -LiteralPath $enabled -Pattern "^mod\.$([regex]::Escape($fw.id))=(true|false)" | Select-Object -First 1
            if ($on -and $on.Matches[0].Groups[1].Value -eq 'false') {
                $checks.Add((New-GenesisCheck "$($fw.name) enabled" 'FAIL' 'ticked off in Patchbay: tick it on the Mods page'))
            } else {
                $checks.Add((New-GenesisCheck "$($fw.name) enabled" 'OK' $(if ($on) { 'enabled' } else { 'not listed yet (new mods default to enabled)' })))
            }
        }
        $cfg = Join-Path $Ctx.PatchbayStateDir "mods\$($fw.id)\config.json"
        $folders = @()
        if (Test-Path -LiteralPath $cfg) { $folders = @((Get-Content -LiteralPath $cfg -Raw | ConvertFrom-Json).folders) }
        $root = $Ctx.DeviceRoot.TrimEnd('\')
        $hit = $folders | Where-Object { $_ -and (($root -ieq $_.TrimEnd('\')) -or $root.StartsWith($_.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) }
        if ($hit) {
            $checks.Add((New-GenesisCheck 'Device folder registered' 'OK' "$root (via '$(@($hit)[0])')"))
        } else {
            $checks.Add((New-GenesisCheck 'Device folder registered' 'WARN' "$root is not under a Patchbay Device Folder ($($folders -join ', ')). Add it in Patchbay > Tools > Device Folders."))
        }
    }

    # loopMIDI ports.
    $lm = $h.loopMidi
    $names = @()
    if (Test-Path $lm.registryKey) {
        $names = @((Get-Item $lm.registryKey).GetValueNames())
    }
    $missing = @($lm.ports | Where-Object { $names -notcontains $_ })
    if ($missing.Count -eq 0) {
        $checks.Add((New-GenesisCheck 'loopMIDI ports' 'OK' ($lm.ports -join ', ')))
    } else {
        $checks.Add((New-GenesisCheck 'loopMIDI ports' 'WARN' "missing in loopMIDI: $($missing -join ', ')"))
    }
    if (-not (Get-Process -Name $lm.process -ErrorAction SilentlyContinue)) {
        $checks.Add((New-GenesisCheck 'loopMIDI running' 'WARN' 'loopMIDI is not running: its ports exist only while it runs'))
    } else {
        $checks.Add((New-GenesisCheck 'loopMIDI running' 'OK' 'running'))
    }

    # Python venv (companion service + host tools).
    $venv = Expand-GenesisPath $h.python.venv $Ctx
    $py = Join-Path $venv 'Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $py)) {
        $checks.Add((New-GenesisCheck 'Python venv' 'WARN' "no $py (companion service and host tools need it; see docs/setup.md)"))
    } else {
        $code = 'import sys; import ' + ($h.python.imports -join ', ') + '; print(sys.version.split()[0])'
        $out = & $py -c $code 2>$null
        if ($LASTEXITCODE -eq 0) {
            $checks.Add((New-GenesisCheck 'Python venv' 'OK' "Python $out, imports $($h.python.imports -join ', ')"))
        } else {
            $checks.Add((New-GenesisCheck 'Python venv' 'WARN' "imports failed ($($h.python.imports -join ', ')): run pip install -e "".[service,host]"""))
        }
    }

    if ($IncludeApiKey) {
        $src = Get-GenesisApiKeySource $Manifest $Ctx
        $checks.Add((New-GenesisCheck 'Anthropic API key' 'INFO' "$src (value never shown; offline: --provider local)"))
    }
    if ($IncludeFirewall) {
        $rule = $null
        try { $rule = Get-NetFirewallRule -DisplayName $h.firewallRuleName -ErrorAction Stop } catch { $rule = $null }
        if ($rule -and ($rule | Where-Object { $_.Enabled -eq 'True' -and $_.Action -eq 'Block' })) {
            $checks.Add((New-GenesisCheck 'Firewall block rule (TCP 58017)' 'OK' $h.firewallRuleName))
        } else {
            $checks.Add((New-GenesisCheck 'Firewall block rule (TCP 58017)' 'WARN' 'absent: other computers can reach port 58017. Use GENESIS.exe "Add firewall rule" or packaging\firewall.ps1'))
        }
    }
    $checks
}

function Write-GenesisChecks($Checks) {
    foreach ($c in $Checks) {
        $color = switch ($c.Status) { 'OK' { 'Green' } 'WARN' { 'Yellow' } 'FAIL' { 'Red' } default { 'Gray' } }
        Write-Host ('[{0,-4}] {1,-34} {2}' -f $c.Status, $c.Check, $c.Detail) -ForegroundColor $color
    }
}

function Read-GenesisInstallRecord([string]$StateDir) {
    $p = Join-Path $StateDir 'install-record.json'
    if (Test-Path -LiteralPath $p) { return (Get-Content -LiteralPath $p -Raw | ConvertFrom-Json) }
    $null
}

function Write-GenesisInstallRecord([string]$StateDir, $Record) {
    New-Item -ItemType Directory -Force $StateDir | Out-Null
    $p = Join-Path $StateDir 'install-record.json'
    $tmp = "$p.tmp"
    $Record | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $tmp -Encoding UTF8
    Move-Item -LiteralPath $tmp -Destination $p -Force
}

Export-ModuleMember -Function *-Genesis*
