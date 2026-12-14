<#
.SYNOPSIS
One-command offline installer for ExcelLens (Windows x64).

.DESCRIPTION
Detects an approved CPython 3.13 x64 installation,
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

# Keep the Python install manager and pip offline even if a runtime is missing.
$PreviousAutoInstall = $env:PYTHON_MANAGER_AUTOMATIC_INSTALL
$PreviousPipConfig = $env:PIP_CONFIG_FILE
try {
$env:PYTHON_MANAGER_AUTOMATIC_INSTALL = "false"
$env:PIP_CONFIG_FILE = "nul"
$VersionSource = Get-Content -Raw -LiteralPath (Join-Path $AppRoot "src\version.py")
$VersionMatch = [regex]::Match($VersionSource, '(?m)^PRODUCT_VERSION = "(3\.4\.0|4\.0\.0)"\s*$')
if (-not $VersionMatch.Success) { throw "Unsupported ExcelLens install identity." }
$ExpectedVersion = $VersionMatch.Groups[1].Value
$NativeInstall = $ExpectedVersion -eq "4.0.0"
Write-Host "=== ExcelLens $ExpectedVersion Offline Installer ===" -ForegroundColor Cyan

# 1. Detect approved 64-bit CPython 3.13
$PyCmd = $null
$PyArgs = @()
$ProbeCode = "import sys, sysconfig; ok = sys.implementation.name == 'cpython' and sys.version_info[:2] == (3, 13) and sysconfig.get_platform() == 'win-amd64' and not sysconfig.get_config_var('Py_GIL_DISABLED'); print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}' if ok else '')"
$Candidates = @(
    @{ Exe = "py"; Extra = @("-3.13") },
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
    Write-Error "Approved 64-bit CPython 3.13 x64 was not found on PATH."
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
$Requirements = @("requirements.txt", "requirements-optional.txt", "requirements-explorer.txt")
if ($NativeInstall) {
    foreach ($PathToCheck in @($AppRoot, $Wheelhouse)) {
        $DriveRoot = [IO.Path]::GetPathRoot($PathToCheck)
        if ($DriveRoot -notmatch '^[A-Za-z]:\\$' -or
            ([IO.DriveInfo]::new($DriveRoot)).DriveType -notin @("Fixed", "Removable")) {
            throw "Use an approved local application folder and wheelhouse."
        }
    }
    $NativeCheck = Join-Path $AppRoot "tools\native_dist\install_check.py"
    & $PyCmd @PyArgs -I -B $NativeCheck preflight $AppRoot $Wheelhouse
    if ($LASTEXITCODE -ne 0) { throw "Native wheelhouse preflight failed." }
    $Requirements += @("requirements-native.txt", "requirements-v2.txt", "requirements-arrow.txt")
}

# 3. Verify wheelhouse SHA256SUMS.txt before installation
$SumsPath = Join-Path $Wheelhouse "SHA256SUMS.txt"
if (-not (Test-Path -LiteralPath $SumsPath -PathType Leaf)) { throw "Missing wheelhouse SHA256SUMS.txt" }
Write-Host "[..] Verifying offline wheelhouse SHA-256 checksums..."
$lines = Get-Content -LiteralPath $SumsPath -Encoding Ascii
if (-not $lines) { throw "Empty SHA256SUMS.txt" }
foreach ($line in $lines) {
    if (-not $line.Trim()) { continue }
    $parts = $line -split "  ", 2
    if ($parts.Count -ne 2 -or $parts[0] -notmatch '^[a-f0-9]{64}$' -or $parts[1] -notmatch '^[A-Za-z0-9_+.-]+\.whl$') {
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

# 4. Create or reuse local virtual environment (no admin required)
$VenvFull = Join-Path $AppRoot $VenvPath
$VenvPython = Join-Path $VenvFull "Scripts\python.exe"
if ($NativeInstall -and ($VenvPath -ne ".venv" -or (Test-Path -LiteralPath $VenvFull))) {
    throw "Install ExcelLens 4.0.0 in a fresh local application folder with the default .venv."
}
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

$VenvProbe = & $VenvPython -c $ProbeCode
if ($LASTEXITCODE -ne 0 -or -not $VenvProbe) {
    throw "Existing environment is incompatible. Install in a new directory with standard Windows x64 CPython 3.13."
}

# 5. Strictly offline, hash-pinned wheel installation
Write-Host "[..] Installing pinned offline dependencies..."
$RequirementArgs = @()
foreach ($File in $Requirements) {
    $RequirementArgs += @("-r", (Join-Path $AppRoot $File))
}
& $VenvPython -m pip --isolated --disable-pip-version-check --no-cache-dir install `
    --no-index --only-binary=:all: --require-hashes --find-links "$Wheelhouse" `
    @RequirementArgs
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
if (($VerOut | Out-String | ConvertFrom-Json).product_version -ne $ExpectedVersion) { throw "Unexpected application version." }
if ($NativeInstall) {
    & $VenvPython -I -B $NativeCheck installed $AppRoot
    if ($LASTEXITCODE -ne 0) { throw "Native runtime verification failed. Check the approved runtime requirements." }
}
Write-Host "[OK] Installed version:" -ForegroundColor Green
Write-Host $VerOut

if (-not $SkipCheck) {
    $CheckDir = Join-Path $AppRoot (".install_check_" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Force -Path $CheckDir | Out-Null
    try {
        & $VenvPython (Join-Path $AppRoot "main.py") --check --output $CheckDir | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "Offline environment verification failed." }
    } finally {
        $OwnedCheck = (Resolve-Path -LiteralPath $CheckDir).Path
        if ((Split-Path -Parent $OwnedCheck) -eq $AppRoot -and $OwnedCheck -eq $CheckDir) {
            Remove-Item -LiteralPath $OwnedCheck -Recurse -Force
        }
    }
}

Write-Host "Qt, PySide6 and Shiboken use LGPLv3. See THIRD_PARTY_NOTICES.txt for sources and replacement instructions."
$Launcher = Join-Path $AppRoot "ExcelLens.cmd"
if ($VenvPath -eq ".venv" -and (Test-Path -LiteralPath $Launcher -PathType Leaf)) {
    Write-Host "[OK] Ready. Launch ExcelLens with: .\ExcelLens.cmd" -ForegroundColor Green
} else {
    Write-Host "[OK] Ready. Launch ExcelLens with: & '$VenvPython' main.py --gui" -ForegroundColor Green
}


# A portable folder shortcut is optional. No changes to Start Menu or Desktop.
$Icon = Join-Path $AppRoot "src\assets\excellens.ico"
$Shortcut = Join-Path $AppRoot "ExcelLens.lnk"
if ($VenvPath -eq ".venv" -and (Test-Path -LiteralPath $Icon) -and -not (Test-Path -LiteralPath $Shortcut)) {
    try {
        $Link = (New-Object -ComObject WScript.Shell).CreateShortcut($Shortcut)
        $Link.TargetPath = Join-Path $VenvFull "Scripts\pythonw.exe"
        $Link.Arguments = '"' + (Join-Path $AppRoot "main.py") + '" --gui'
        $Link.WorkingDirectory = $AppRoot
        $Link.IconLocation = "$Icon,0"
        $Link.Save()
    } catch {
        Write-Warning "Shortcut unavailable. Use ExcelLens.cmd."
    }
}
} finally {
    $env:PYTHON_MANAGER_AUTOMATIC_INSTALL = $PreviousAutoInstall
    $env:PIP_CONFIG_FILE = $PreviousPipConfig
}
