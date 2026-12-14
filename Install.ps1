<#
.SYNOPSIS
Universal offline/connected installer for ExcelLens (Windows x64, CPython 3.15 & 3.13).

.DESCRIPTION
Detects an approved standard Windows x64 CPython 3.15 or 3.13 installation
(preferring 3.15 when both are present unless -Python is specified),
creates the local .venv environment without administrator rights, verifies local
wheelhouse SHA-256 integrity and interpreter-specific manifests, installs pinned
wheels strictly offline (--no-index --only-binary=:all: --require-hashes), and
verifies the installed native engine and launcher.
#>
[CmdletBinding()]
param(
    [string]$Wheelhouse = "",
    [string]$PreparationKit = "",
    [string]$Python = "",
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
$VersionMatch = [regex]::Match($VersionSource, '(?m)^PRODUCT_VERSION = "(3\.4\.0|4\.0\.0|4\.0\.1)"\s*$')
if (-not $VersionMatch.Success) { throw "Unsupported ExcelLens install identity." }
$ExpectedVersion = $VersionMatch.Groups[1].Value
$NativeInstall = $ExpectedVersion -in @("4.0.0", "4.0.1")
Write-Host "=== ExcelLens $ExpectedVersion Installer ===" -ForegroundColor Cyan

# 1. Detect approved standard 64-bit CPython 3.15 or 3.13 (preferring 3.15)
$ProbeCode = @"
import json, sys, sysconfig
info = {
    'impl': sys.implementation.name,
    'major': sys.version_info.major,
    'minor': sys.version_info.minor,
    'micro': sys.version_info.micro,
    'platform': sysconfig.get_platform(),
    'free_threaded': bool(sysconfig.get_config_var('Py_GIL_DISABLED')),
    'exe': sys.executable,
}
print(json.dumps(info))
"@

function Test-PythonCandidate {
    param([string]$Exe, [string[]]$Extra, [string]$RequiredMinor = "")
    if (-not (Test-Path -LiteralPath $Exe -PathType Leaf)) {
        $cmdInfo = Get-Command $Exe -ErrorAction SilentlyContinue
        if (-not $cmdInfo) { return $null }
    }
    try {
        $raw = if ($Extra.Count -gt 0) {
            & $Exe @Extra -I -B -c $ProbeCode 2>$null
        } else {
            & $Exe -I -B -c $ProbeCode 2>$null
        }
        if ($LASTEXITCODE -ne 0 -or -not $raw) { return $null }
        $info = ($raw | Out-String).Trim() | ConvertFrom-Json
    } catch {
        return $null
    }
    $verShort = "$($info.major).$($info.minor)"
    $verFull = "$($info.major).$($info.minor).$($info.micro)"
    $reason = ""
    if ($info.impl -ne "cpython") {
        $reason = "unsupported implementation '$($info.impl)' (standard CPython required)"
    } elseif ($info.platform -ne "win-amd64") {
        $reason = "unsupported architecture '$($info.platform)' (Windows x64 win-amd64 required)"
    } elseif ($info.free_threaded) {
        $reason = "free-threaded CPython $verFull is unsupported (standard GIL-enabled CPython required)"
    } elseif ($verShort -notin @("3.15", "3.13")) {
        $reason = "unsupported Python $verFull (CPython 3.15 or 3.13 x64 required)"
    } elseif ($RequiredMinor -and $verShort -ne $RequiredMinor) {
        $reason = "found Python $verFull, but $RequiredMinor was requested"
    }
    return [PSCustomObject]@{
        Exe      = $Exe
        Extra    = $Extra
        Ok       = ($reason -eq "")
        Reason   = $reason
        VerShort = $verShort
        VerFull  = $verFull
        Info     = $info
    }
}

$Candidates = @()
$RequiredMinor = ""
if ($Python) {
    $trimmed = $Python.Trim()
    if ($trimmed -in @("3.15", "3.13")) {
        $RequiredMinor = $trimmed
        $Candidates += @{ Exe = "py"; Extra = @("-$trimmed") }
        $Candidates += @{ Exe = "python$trimmed"; Extra = @() }
        $Candidates += @{ Exe = "python"; Extra = @() }
        $Candidates += @{ Exe = "python3"; Extra = @() }
        $verNum = $trimmed.Replace(".", "")
        foreach ($dir in @(
            (Join-Path $env:LOCALAPPDATA "Programs\Python\Python$verNum"),
            "C:\Program Files\Python$verNum",
            "C:\Python$verNum"
        )) {
            $exePath = Join-Path $dir "python.exe"
            if (Test-Path -LiteralPath $exePath -PathType Leaf) {
                $Candidates += @{ Exe = $exePath; Extra = @() }
            }
        }
    } else {
        if (-not (Test-Path -LiteralPath $trimmed -PathType Leaf)) {
            Write-Error "Specified -Python interpreter not found at '$trimmed'."
            exit 5
        }
        $Candidates += @{ Exe = $trimmed; Extra = @() }
    }
} else {
    # Auto-detect order: prefer CPython 3.15 x64, then CPython 3.13 x64
    $Candidates += @{ Exe = "py"; Extra = @("-3.15") }
    $Candidates += @{ Exe = "python3.15"; Extra = @() }
    foreach ($dir in @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python315"),
        "C:\Program Files\Python315",
        "C:\Python315"
    )) {
        $exePath = Join-Path $dir "python.exe"
        if (Test-Path -LiteralPath $exePath -PathType Leaf) {
            $Candidates += @{ Exe = $exePath; Extra = @() }
        }
    }
    $Candidates += @{ Exe = "py"; Extra = @("-3.13") }
    $Candidates += @{ Exe = "python3.13"; Extra = @() }
    foreach ($dir in @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313"),
        "C:\Program Files\Python313",
        "C:\Python313"
    )) {
        $exePath = Join-Path $dir "python.exe"
        if (Test-Path -LiteralPath $exePath -PathType Leaf) {
            $Candidates += @{ Exe = $exePath; Extra = @() }
        }
    }
    $Candidates += @{ Exe = "py"; Extra = @("-3") }
    $Candidates += @{ Exe = "python"; Extra = @() }
    $Candidates += @{ Exe = "python3"; Extra = @() }
}

$Selected = $null
$Rejected = @()
foreach ($cand in $Candidates) {
    $res = Test-PythonCandidate -Exe $cand.Exe -Extra $cand.Extra -RequiredMinor $RequiredMinor
    if ($null -eq $res) { continue }
    if ($res.Ok) {
        if ($null -eq $Selected -or ($res.VerShort -eq "3.15" -and $Selected.VerShort -ne "3.15")) {
            $Selected = $res
            if ($Selected.VerShort -eq "3.15" -or $RequiredMinor) { break }
        }
    } else {
        $Rejected += "$($cand.Exe) $($cand.Extra -join ' '): $($res.Reason)"
    }
}

if (-not $Selected) {
    $detail = if ($Rejected.Count -gt 0) { " Rejected interpreters: $($Rejected -join '; ')" } else { "" }
    Write-Error "Approved standard Windows x64 CPython 3.15 or 3.13 (GIL-enabled) was not found.$detail Pass -Python '<path-to-python.exe>' or '-Python 3.15' / '-Python 3.13'."
    exit 5
}

$PyCmd = $Selected.Exe
$PyArgs = $Selected.Extra
$PyMinor = $Selected.VerShort
Write-Host "[OK] Selected CPython $($Selected.VerFull) (win-amd64) via '$PyCmd $($PyArgs -join ' ')'" -ForegroundColor Green

# 2. Optional single-command connected preparation from Preparation Kit
if ($PreparationKit) {
    if ($Wheelhouse) { throw "Specify either -Wheelhouse (offline) or -PreparationKit (connected), not both." }
    $KitDir = (Resolve-Path -LiteralPath $PreparationKit).Path
    $PrepScript = Join-Path $KitDir "Prepare-Offline_py.txt"
    if (-not (Test-Path -LiteralPath $PrepScript -PathType Leaf)) {
        throw "Prepare-Offline_py.txt not found in '$KitDir'."
    }
    $PrepOut = Join-Path $AppRoot (".prepared_py" + $PyMinor.Replace(".", ""))
    $PrepExtract = Join-Path $PrepOut "Offline"
    if (Test-Path -LiteralPath $PrepOut) {
        throw "Preparation directory '$PrepOut' already exists. Install in a fresh local folder."
    }
    Write-Host "[..] Preparing verified wheels for Python $PyMinor from Preparation Kit..."
    & $PyCmd @PyArgs -I -B $PrepScript --python $PyMinor --output $PrepOut
    if ($LASTEXITCODE -ne 0) { throw "Preparation Kit verification failed." }
    $PrivZip = Get-ChildItem -LiteralPath $PrepOut -Filter "ExcelLens-v*-Offline-PRIVATE*.zip" | Select-Object -First 1
    if (-not $PrivZip) { throw "Prepared offline ZIP not found in '$PrepOut'." }
    $Sidecar = "$($PrivZip.FullName).sha256"
    $ExpHash = ((Get-Content -LiteralPath $Sidecar -Raw).Trim() -split '\s+')[0].ToLowerInvariant()
    $ActHash = (Get-FileHash -LiteralPath $PrivZip.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($ActHash -ne $ExpHash) { throw "Prepared archive SHA-256 verification failed." }
    Expand-Archive -LiteralPath $PrivZip.FullName -DestinationPath $PrepExtract -Force
    $Wheelhouse = Join-Path $PrepExtract "wheelhouse"
}

# 3. Resolve local offline wheelhouse
if (-not $Wheelhouse) {
    $Wheelhouse = Join-Path $AppRoot "wheelhouse"
}
if (-not (Test-Path -LiteralPath $Wheelhouse -PathType Container)) {
    Write-Error "Offline wheelhouse folder not found at '$Wheelhouse'. Pass -Wheelhouse '<local-path>' (offline) or -PreparationKit '<kit-path>' (connected)."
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

# 4. Verify wheelhouse SHA256SUMS.txt before installation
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

# 5. Create local virtual environment (no admin required)
$VenvFull = Join-Path $AppRoot $VenvPath
$VenvPython = Join-Path $VenvFull "Scripts\python.exe"
if ($NativeInstall -and ($VenvPath -ne ".venv" -or (Test-Path -LiteralPath $VenvFull))) {
    throw "Install ExcelLens $ExpectedVersion in a fresh local application folder with the default .venv."
}
if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
    Write-Host "[..] Creating local virtual environment at '$VenvPath' (Python $PyMinor)..."
    & $PyCmd @PyArgs -m venv $VenvFull
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
        Write-Error "Failed to create virtual environment at '$VenvFull'."
        exit 5
    }
} else {
    Write-Host "[OK] Reusing existing local virtual environment at '$VenvPath'." -ForegroundColor Green
}

$VenvCheck = Test-PythonCandidate -Exe $VenvPython -Extra @() -RequiredMinor $PyMinor
if (-not $VenvCheck -or -not $VenvCheck.Ok) {
    throw "Virtual environment is incompatible. Install in a new directory with standard Windows x64 CPython 3.15 or 3.13."
}

# 6. Strictly offline, hash-pinned wheel installation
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

# 7. Verify application version, native engine identity, offline environment, and launcher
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
