<#
.SYNOPSIS
One-command offline installer for ExcelLens 3.2.1 (Windows x64).

.DESCRIPTION
Detects an approved Python 3.12+ (recommended 3.13 x64) installation,
creates or reuses the local .venv environment without administrator rights,
verifies local wheelhouse SHA-256 integrity, installs pinned wheels strictly
offline (--no-index --only-binary=:all: --require-hashes), verifies the
installation, and confirms the ExcelLens.cmd launcher.
#>
[CmdletBinding()]
param(
    [string]$Wheelhouse = "",
    [string]$VenvPath = ".venv",
    [switch]$SkipCheck
)

$ErrorActionPreference = "Stop"
$AppRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $AppRoot) { $AppRoot = (Get-Location).Path }
Set-Location -LiteralPath $AppRoot

Write-Host "=== ExcelLens 3.2.1 Offline Installer ===" -ForegroundColor Cyan

# 1. Detect approved 64-bit Python >= 3.12 (prefer 3.13)
$PyCmd = $null
$PyArgs = @()
$ProbeCode = "import sys, struct; ok = sys.version_info >= (3, 12) and struct.calcsize('P') * 8 == 64; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}' if ok else '')"
$Candidates = @(
    @{ Exe = "py"; Extra = @("-3.13") },
    @{ Exe = "py"; Extra = @("-3.12") },
    @{ Exe = "py"; Extra = @("-3") },
    @{ Exe = "python"; Extra = @() },
    @{ Exe = "python3"; Extra = @() }
)
foreach ($cand in $Candidates) {
    $exe = $cand.Exe
    [string[]]$extra = $cand.Extra
    $cmdInfo = Get-Command $exe -ErrorAction SilentlyContinue
    if (-not $cmdInfo) { continue }
    try {
        $probe = if ($extra.Count -gt 0) {
            & $exe @extra -c $ProbeCode 2>$null
        } else {
            & $exe -c $ProbeCode 2>$null
        }
        if ($LASTEXITCODE -eq 0 -and $probe -and $probe.Trim() -ne "") {
            $PyCmd = $exe
            $PyArgs = $extra
            Write-Host "[OK] Found Python $($probe.Trim()) (64-bit) via '$exe $($extra -join ' ')'" -ForegroundColor Green
            break
        }
    } catch {
        continue
    }
}

if (-not $PyCmd) {
    Write-Error "Approved 64-bit Python 3.12+ (recommended 3.13 x64) was not found on PATH."
    exit 5
}

# 2. Resolve local offline wheelhouse
if (-not $Wheelhouse) {
    $Wheelhouse = Join-Path $AppRoot "wheelhouse"
}
if (-not (Test-Path -LiteralPath $Wheelhouse -PathType Container)) {
    Write-Error "Offline wheelhouse folder not found at '$Wheelhouse'. Pass -Wheelhouse '<local-path>'."
    exit 2
}
$Wheelhouse = (Resolve-Path -LiteralPath $Wheelhouse).Path

# 3. Verify wheelhouse SHA256SUMS.txt if present
$SumsPath = Join-Path $Wheelhouse "SHA256SUMS.txt"
if (Test-Path -LiteralPath $SumsPath -PathType Leaf) {
    Write-Host "[..] Verifying offline wheelhouse SHA-256 checksums..."
    $lines = Get-Content -LiteralPath $SumsPath -Encoding Ascii
    foreach ($line in $lines) {
        if (-not $line.Trim()) { continue }
        $parts = $line -split "  ", 2
        if ($parts.Count -ne 2) {
            Write-Error "Malformed SHA256SUMS.txt entry: $line"
            exit 4
        }
        $expected = $parts[0].Trim().ToLowerInvariant()
        $whlFile = Join-Path $Wheelhouse $parts[1].Trim()
        if (-not (Test-Path -LiteralPath $whlFile -PathType Leaf)) {
            Write-Error "Missing wheel file: $($parts[1].Trim())"
            exit 4
        }
        $actual = (Get-FileHash -LiteralPath $whlFile -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actual -ne $expected) {
            Write-Error "SHA-256 mismatch for $($parts[1].Trim())"
            exit 4
        }
    }
    Write-Host "[OK] Wheelhouse integrity verified." -ForegroundColor Green
}

# 4. Create or reuse local virtual environment (no admin required)
$VenvFull = Join-Path $AppRoot $VenvPath
$VenvPython = Join-Path $VenvFull "Scripts\python.exe"
if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
    Write-Host "[..] Creating local virtual environment at '$VenvPath'..."
    & $PyCmd @PyArgs -m venv $VenvFull
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
        Write-Error "Failed to create virtual environment at '$VenvFull'."
        exit 5
    }
} else {
    Write-Host "[OK] Reusing existing local virtual environment at '$VenvPath'." -ForegroundColor Green
}

# 5. Strictly offline, hash-pinned wheel installation
Write-Host "[..] Installing pinned offline dependencies..."
& $VenvPython -m pip --disable-pip-version-check install `
    --no-index --only-binary=:all: --require-hashes --find-links "$Wheelhouse" `
    -r (Join-Path $AppRoot "requirements.txt") `
    -r (Join-Path $AppRoot "requirements-optional.txt") `
    -r (Join-Path $AppRoot "requirements-explorer.txt")
if ($LASTEXITCODE -ne 0) {
    Write-Error "Offline dependency installation failed."
    exit 5
}

& $VenvPython -m pip check
if ($LASTEXITCODE -ne 0) {
    Write-Error "pip check reported dependency conflicts."
    exit 5
}

# 6. Verify application version, offline environment, and launcher
$VerOut = & $VenvPython (Join-Path $AppRoot "main.py") --version
if ($LASTEXITCODE -ne 0) {
    Write-Error "ExcelLens --version verification failed."
    exit 5
}
Write-Host "[OK] Installed version:" -ForegroundColor Green
Write-Host $VerOut

if (-not $SkipCheck) {
    $CheckDir = Join-Path $AppRoot ".install_check_tmp"
    New-Item -ItemType Directory -Force -Path $CheckDir | Out-Null
    try {
        & $VenvPython (Join-Path $AppRoot "main.py") --check --output $CheckDir | Out-Null
    } finally {
        Remove-Item -Recurse -Force $CheckDir -ErrorAction SilentlyContinue
    }
}

$Launcher = Join-Path $AppRoot "ExcelLens.cmd"
if (Test-Path -LiteralPath $Launcher -PathType Leaf) {
    Write-Host "[OK] Ready. Launch ExcelLens with: .\ExcelLens.cmd" -ForegroundColor Green
} else {
    Write-Host "[OK] Ready. Launch ExcelLens with: & '$VenvPython' main.py --gui" -ForegroundColor Green
}
