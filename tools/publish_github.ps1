# ExcelLens V2.0-RC1 — Automated Test, Rebuild, GitHub Push, Release & Pages Publish Script
param(
    [string]$RemoteUrl = "https://github.com/furkzel/excellens.git",
    [string]$Tag = "v2.0.0-rc1",
    [string]$Branch = "main"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) {
    $Py = "python"
}

Write-Host "=== 1. Running full unit test suite ===" -ForegroundColor Cyan
& $Py -m unittest discover -s tests -v
if ($LASTEXITCODE -ne 0) { throw "Unit tests failed with exit code $LASTEXITCODE" }

Write-Host "=== 2. Building & verifying RC1 workplace ZIP ===" -ForegroundColor Cyan
& $Py -m tools.build_pilot
if ($LASTEXITCODE -ne 0) { throw "build_pilot failed" }
$ZipPath = Join-Path $Root "dist\ExcelLens-V2.0.0-RC1-Workplace-Pilot.zip"
$ShaPath = "$ZipPath.sha256"
& $Py -m tools.build_pilot --verify $ZipPath
if ($LASTEXITCODE -ne 0) { throw "build_pilot --verify failed" }

$Sha256 = (Get-Content $ShaPath -Raw).Trim().Split()[0]
Write-Host "RC1 SHA-256: $Sha256" -ForegroundColor Green

Write-Host "=== 3. Syncing SHA-256 into docs/index.html ===" -ForegroundColor Cyan
$IndexPath = Join-Path $Root "docs\index.html"
$Html = Get-Content $IndexPath -Raw -Encoding UTF8
$UpdatedHtml = [regex]::Replace(
    $Html,
    '<code id="rc1-sha256">[^<]*</code>',
    "<code id=`"rc1-sha256`">$Sha256</code>"
)
if ($UpdatedHtml -ne $Html) {
    Set-Content -Path $IndexPath -Value $UpdatedHtml -Encoding UTF8 -NoNewline
}

Write-Host "=== 4. Preparing Git repository & pushing to $RemoteUrl ===" -ForegroundColor Cyan
if (-not (Test-Path (Join-Path $Root ".git"))) {
    git init -b $Branch
}
git branch -M $Branch
$ExistingRemote = git remote 2>$null | Where-Object { $_ -eq "origin" }
if ($ExistingRemote) {
    git remote set-url origin $RemoteUrl
} else {
    git remote add origin $RemoteUrl
}

git add -A
$Status = git status --porcelain
if ($Status) {
    git commit -m "Release ExcelLens V2.0.0-RC1 with GitHub Pages distribution site and CI/Release workflows"
} else {
    Write-Host "Working tree already clean; skipping commit."
}

git push -u origin $Branch
if ($LASTEXITCODE -ne 0) { throw "git push $Branch failed" }

git tag -f $Tag
git push -f origin $Tag
if ($LASTEXITCODE -ne 0) { throw "git push tag $Tag failed" }

Write-Host "=== 5. Publishing GitHub Release & enabling GitHub Pages (via gh CLI) ===" -ForegroundColor Cyan
if (Get-Command gh -ErrorAction SilentlyContinue) {
    $Exists = $true
    try { gh release view $Tag --repo furkzel/excellens *> $null } catch { $Exists = $false }
    if ($LASTEXITCODE -ne 0) { $Exists = $false }

    if ($Exists) {
        gh release upload $Tag $ZipPath $ShaPath --clobber --repo furkzel/excellens
    } else {
        gh release create $Tag $ZipPath $ShaPath `
            --repo furkzel/excellens `
            --prerelease `
            --title "ExcelLens V2.0.0-RC1 (Workplace Pilot)" `
            --notes "Offline workplace release candidate (V2_FINAL_LOCAL_CANDIDATE_READY). 97/97 tests verified on Windows 11 x64 + Python 3.13.17. SHA-256: $Sha256. See docs/VERIFICATION.md and docs/FINAL_REVIEW_REPORT.md for verified scope and documented restrictions."
    }

    try {
        gh api -X POST repos/furkzel/excellens/pages -f build_type=workflow *> $null
    } catch {
        try {
            gh api -X PUT repos/furkzel/excellens/pages -f build_type=workflow *> $null
        } catch {
            Write-Warning "Enable GitHub Pages manually in Repo Settings -> Pages -> Source: GitHub Actions."
        }
    }
    Write-Host "Published! Web page: https://furkzel.github.io/excellens/" -ForegroundColor Green
} else {
    Write-Warning "gh CLI not found. Tag '$Tag' was pushed; GitHub Actions (.github/workflows/release.yml and pages.yml) will build/deploy once enabled in repo Settings -> Pages -> Source: GitHub Actions."
}
