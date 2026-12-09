# ExcelLens — Non-Destructive Verification, Candidate Build, and Owner-Authorized Publish Script
param(
    [string]$RemoteUrl = "https://github.com/furkzel/excellens.git",
    [string]$Tag = "",
    [string]$Branch = "main",
    [switch]$ConfirmPublish
)

$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) {
    $Py = "python"
}

Write-Host "=== 1. Verifying wheelhouse manifest & SHA-256 sums ===" -ForegroundColor Cyan
& $Py -m tools.build_pilot --verify-wheels

Write-Host "=== 2. Running full unit test suite ===" -ForegroundColor Cyan
& $Py -m unittest discover -s tests -v

if (-not $ConfirmPublish) {
    Write-Host "Verification passed. Stopping before tag/push/release because -ConfirmPublish was not specified." -ForegroundColor Yellow
    exit 0
}

if (-not $Tag) {
    throw "Explicit -Tag (e.g. -Tag v2.0.0-rc2) is required when -ConfirmPublish is set."
}

$ExistingLocalTag = git tag -l $Tag
if ($ExistingLocalTag) {
    throw "Refusing to overwrite existing local git tag '$Tag'."
}

$ArchiveName = "ExcelLens-$Tag-Windows.zip"
Write-Host "=== 3. Building & verifying $ArchiveName ===" -ForegroundColor Cyan
& $Py -m tools.build_pilot --name $ArchiveName
$ZipPath = Join-Path $Root "dist\$ArchiveName"
$ShaPath = "$ZipPath.sha256"
& $Py -m tools.build_pilot --verify $ZipPath

$Sha256 = (Get-Content $ShaPath -Raw).Trim().Split()[0]
Write-Host "Archive SHA-256: $Sha256" -ForegroundColor Green

$Status = git status --porcelain
if ($Status) {
    throw "Working tree is not clean; commit and review changes explicitly before publishing tag '$Tag'."
}

git push origin $Branch
git tag -a $Tag -m "ExcelLens $Tag"
git push origin $Tag

if (Get-Command gh -ErrorAction SilentlyContinue) {
    $Exists = $true
    try { gh release view $Tag --repo furkzel/excellens *> $null } catch { $Exists = $false }
    if ($LASTEXITCODE -ne 0) { $Exists = $false }
    if ($Exists) {
        throw "Refusing to overwrite existing GitHub Release for tag '$Tag'."
    }
    $IsPrerelease = $Tag -match "rc|alpha|beta"
    if ($IsPrerelease) {
        gh release create $Tag $ZipPath $ShaPath `
            --repo furkzel/excellens `
            --prerelease `
            --title "ExcelLens $Tag" `
            --notes "Offline ExcelLens pre-release $Tag. SHA-256: $Sha256."
    } else {
        gh release create $Tag $ZipPath $ShaPath `
            --repo furkzel/excellens `
            --title "ExcelLens $Tag" `
            --notes "Offline ExcelLens release $Tag. SHA-256: $Sha256."
    }
}
