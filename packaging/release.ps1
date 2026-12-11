<#
.SYNOPSIS
  Publish packaging\dist\GENESIS.exe as a new GitHub release of this (public) repo.

.DESCRIPTION
  Run after packaging\build_exe.ps1. Refuses a dirty working tree or an exe older than the
  last commit, pushes main, tags the next version (vMAJOR.MINOR.PATCH; -Bump picks the part,
  default patch) and uploads the exe. Prints the release page and the fixed link that always
  downloads the newest version:
    https://github.com/<owner>/<repo>/releases/latest/download/GENESIS.exe
  The repo is public: anyone with the link can download.

.EXAMPLE
  .\packaging\release.ps1 -Notes "Bass accents follow the beat; melody ends on the root."
#>
param(
    [Parameter(Mandatory = $true)][string]$Notes,
    [ValidateSet('patch', 'minor', 'major')][string]$Bump = 'patch',
    [string]$Exe = (Join-Path $PSScriptRoot 'dist\GENESIS.exe')
)
$ErrorActionPreference = 'Stop'
$Repo = Split-Path $PSScriptRoot -Parent
Push-Location $Repo
try {
    if (git status --porcelain) { throw 'Working tree has uncommitted changes: commit first.' }
    if (-not (Test-Path $Exe)) { throw "No exe at $Exe (run packaging\build_exe.ps1)." }
    $commitTime = [DateTimeOffset]::FromUnixTimeSeconds([int64](git log -1 --format=%ct)).LocalDateTime
    if ((Get-Item $Exe).LastWriteTime -lt $commitTime.AddMinutes(-30)) {
        throw 'GENESIS.exe is older than the last commit: rebuild it with packaging\build_exe.ps1.'
    }
    # git writes progress to stderr; under 'Stop' Windows PowerShell 5.1 would abort on it
    $ErrorActionPreference = 'Continue'
    git push origin main 2>&1 | ForEach-Object { Write-Host "$_" }
    $code = $LASTEXITCODE
    $ErrorActionPreference = 'Stop'
    if ($code) { throw 'git push failed' }

    $tags = @(git tag --list 'v*' | ForEach-Object {
        if ($_ -match '^v(\d+)\.(\d+)\.(\d+)$') { [version]"$($Matches[1]).$($Matches[2]).$($Matches[3])" } })
    if ($tags.Count -eq 0) {
        $next = [version]'0.1.0'
    } else {
        $last = ($tags | Sort-Object)[-1]
        $next = switch ($Bump) {
            'major' { [version]"$($last.Major + 1).0.0" }
            'minor' { [version]"$($last.Major).$($last.Minor + 1).0" }
            default { [version]"$($last.Major).$($last.Minor).$($last.Build + 1)" }
        }
    }
    $tag = "v$next"
    $sha = (Get-FileHash $Exe -Algorithm SHA256).Hash.ToLower()
    $body = "$Notes`n`nGENESIS.exe SHA-256: ``$sha``"
    gh release create $tag $Exe --target main --title "GENESIS $tag" --notes $body --latest
    if ($LASTEXITCODE) { throw 'gh release create failed' }
    git fetch --tags --quiet

    $slug = gh repo view --json nameWithOwner --jq .nameWithOwner
    Write-Host ''
    Write-Host "Release:       https://github.com/$slug/releases/tag/$tag"
    Write-Host "Latest (fixed): https://github.com/$slug/releases/latest/download/GENESIS.exe"
} finally {
    Pop-Location
}
