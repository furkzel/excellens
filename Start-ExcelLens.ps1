<#
.SYNOPSIS
    One-command offline installer and launcher for ExcelLens v4.0.4 (Native Rust Engine).
.DESCRIPTION
    Automatically locates a supported 64-bit CPython interpreter (3.13 or 3.15),
    creates or reuses an isolated .venv, verifies wheelhouse integrity and ABI
    compatibility, installs exclusively offline from the local wheelhouse, verifies
    the native Rust engine identity, and launches the ExcelLens desktop GUI.
#>
[CmdletBinding()]
param(
    [string]$Wheelhouse = "",
    [string]$VenvPath = "",
    [string]$PythonPath = "",
    [string]$Workbook = "",
    [ValidateSet("en", "tr")]
    [string]$Lang = "en",
    [switch]$Reinstall,
    [switch]$NoLaunch
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$AppVersion = "4.0.4"
$NativeVersion = "4.0.2"

function Write-Step([string]$Message) {
    Write-Host "[ExcelLens] $Message" -ForegroundColor Cyan
}

function Fail-Actionable([string]$Title, [string]$Detail) {
    Write-Host ""
    Write-Host "ERROR: $Title" -ForegroundColor Red
    Write-Host "  $Detail" -ForegroundColor Yellow
    Write-Host ""
    exit 1
}

function Test-SupportedPython([string]$ExePath) {
    if (-not $ExePath -or -not (Test-Path -LiteralPath $ExePath)) {
        return $null
    }
    try {
        $probe = & $ExePath -c "import json, platform, struct, sys; print(json.dumps({'impl': platform.python_implementation(), 'major': sys.version_info[0], 'minor': sys.version_info[1], 'micro': sys.version_info[2], 'bits': struct.calcsize('P')*8, 'exe': sys.executable}))" 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $probe) { return $null }
        $info = $probe | ConvertFrom-Json
        if ($info.impl -eq "CPython" -and $info.bits -eq 64 -and $info.major -eq 3 -and ($info.minor -eq 13 -or $info.minor -eq 15)) {
            $info | Add-Member -NotePropertyName "abi" -NotePropertyValue ("cp3{0}" -f $info.minor) -Force
            return $info
        }
    } catch {
        return $null
    }
    return $null
}

function Resolve-SupportedPython([string]$ExplicitPath) {
    if ($ExplicitPath) {
        $info = Test-SupportedPython $ExplicitPath
        if ($null -eq $info) {
            Fail-Actionable "Unsupported Python interpreter specified." "Path '$ExplicitPath' must be 64-bit CPython 3.13 or 3.15 (3.14 is not supported)."
        }
        return $info
    }

    $candidates = New-Object System.Collections.Generic.List[string]

    # Prefer py launcher for 3.15 then 3.13
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        foreach ($flag in @("-3.15-64", "-3.13-64")) {
            try {
                $resolved = (& $pyLauncher.Source $flag -c "import sys; print(sys.executable)" 2>$null)
                if ($LASTEXITCODE -eq 0 -and $resolved) { $candidates.Add($resolved.Trim()) }
            } catch {}
        }
    }

    # Standard installation directories and uv managed interpreters
    $stdPaths = @(
        "$env:LOCALAPPDATA\Programs\Python\Python315\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe",
        "C:\Program Files\Python315\python.exe",
        "C:\Program Files\Python313\python.exe"
    )
    foreach ($p in $stdPaths) {
        if (Test-Path -LiteralPath $p) { $candidates.Add($p) }
    }
    $uvRoot = "$env:APPDATA\uv\python"
    if (Test-Path -LiteralPath $uvRoot) {
        Get-ChildItem -Path $uvRoot -Directory -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match "^cpython-3\.(15|13)\." -and $_.Name -match "x86_64" } |
            Sort-Object Name -Descending |
            ForEach-Object {
                $p = Join-Path $_.FullName "python.exe"
                if (Test-Path -LiteralPath $p) { $candidates.Add($p) }
            }
    }

    foreach ($cmd in @("python3.15", "python3.13", "python")) {
        $found = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($found) { $candidates.Add($found.Source) }
    }

    $seen = @{}
    foreach ($cand in $candidates) {
        $norm = $cand.ToLowerInvariant()
        if ($seen.ContainsKey($norm)) { continue }
        $seen[$norm] = $true
        $info = Test-SupportedPython $cand
        if ($null -ne $info) { return $info }
    }

    Fail-Actionable "No supported CPython x64 interpreter found." "Install 64-bit CPython 3.13 or 3.15 (CPython 3.14 is unsupported), or pass -PythonPath <path\to\python.exe>."
}

function Resolve-WheelhousePath([string]$InputPath) {
    if ($InputPath) {
        if (-not (Test-Path -LiteralPath $InputPath -PathType Container)) {
            Fail-Actionable "Wheelhouse directory not found." "Specified path '$InputPath' does not exist."
        }
        return (Resolve-Path -LiteralPath $InputPath).Path
    }
    $sub = Join-Path $PSScriptRoot "wheelhouse"
    if (Test-Path -LiteralPath $sub -PathType Container) {
        return (Resolve-Path -LiteralPath $sub).Path
    }
    $localWhls = Get-ChildItem -LiteralPath $PSScriptRoot -Filter "*.whl" -File -ErrorAction SilentlyContinue
    if ($localWhls) {
        return (Resolve-Path -LiteralPath $PSScriptRoot).Path
    }
    Fail-Actionable "Local wheelhouse not found." "Place the offline wheelhouse in '$sub' or alongside Start-ExcelLens.ps1, or pass -Wheelhouse <dir>."
}

function Verify-WheelhouseIntegrity([string]$WhlDir, [string]$AbiTag) {
    $appWheel = Join-Path $WhlDir "excellens-$AppVersion-py3-none-any.whl"
    if (-not (Test-Path -LiteralPath $appWheel -PathType Leaf)) {
        Fail-Actionable "Application wheel missing from wheelhouse." "Expected 'excellens-$AppVersion-py3-none-any.whl' in '$WhlDir'."
    }

    $nativeWheel = Join-Path $WhlDir "excellens_native-$NativeVersion-$AbiTag-$AbiTag-win_amd64.whl"
    if (-not (Test-Path -LiteralPath $nativeWheel -PathType Leaf)) {
        Fail-Actionable "Compatible native engine wheel missing for $AbiTag." "Expected 'excellens_native-$NativeVersion-$AbiTag-$AbiTag-win_amd64.whl' in '$WhlDir'. Ensure you downloaded the $AbiTag wheelhouse."
    }

    $sumsPath = Join-Path $WhlDir "SHA256SUMS.txt"
    if (Test-Path -LiteralPath $sumsPath -PathType Leaf) {
        Write-Step "Verifying wheelhouse SHA-256 checksums..."
        $lines = Get-Content -LiteralPath $sumsPath -ErrorAction Stop
        $verified = 0
        foreach ($raw in $lines) {
            $line = $raw.Trim()
            if (-not $line -or $line.StartsWith("#")) { continue }
            if ($line -match "^([0-9a-fA-F]{64})\s+\*?(.+)$") {
                $expectedHash = $Matches[1].ToLowerInvariant()
                $fileName = $Matches[2].Trim()
                if (-not $fileName.EndsWith(".whl")) { continue }
                # Ignore wheels belonging to another Python ABI if a combined checksum file is used
                if ($fileName -match "-cp3\d\d-cp3\d\d-" -and $fileName -notmatch "-$AbiTag-$AbiTag-") { continue }
                $targetFile = Join-Path $WhlDir $fileName
                if (-not (Test-Path -LiteralPath $targetFile -PathType Leaf)) {
                    Fail-Actionable "Wheel listed in SHA256SUMS.txt is missing." "Missing file: '$fileName' in '$WhlDir'."
                }
                $actualHash = (Get-FileHash -LiteralPath $targetFile -Algorithm SHA256).Hash.ToLowerInvariant()
                if ($actualHash -ne $expectedHash) {
                    Fail-Actionable "Wheelhouse integrity check failed (SHA-256 mismatch)." "File '$fileName' failed checksum verification. Re-download the wheelhouse."
                }
                $verified++
            }
        }
        Write-Step "Verified $verified wheelhouse package checksum(s)."
    }
}

function Verify-InstalledEnvironment([string]$VenvPython) {
    if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
        return @{ ok = $false; reason = "venv_missing" }
    }
    $verifyScript = @"
import importlib, json, sys
out = {'ok': False, 'reason': 'unknown'}
try:
    from src.version import PRODUCT_VERSION
    if PRODUCT_VERSION != '$AppVersion':
        out = {'ok': False, 'reason': f'version_mismatch:{PRODUCT_VERSION}'}
    else:
        for mod in ('PySide6.QtWidgets', 'defusedxml', 'openpyxl', 'python_calamine', 'sqlglot', 'duckdb', 'polars', 'pyarrow', 'excellens_native'):
            importlib.import_module(mod)
        from src.explorer.native_adapter import probe_native_engine
        st = probe_native_engine(native_enabled=True)
        if not st.available or st.backend != 'native':
            out = {'ok': False, 'reason': f'native_unavailable:{st.reason}'}
        else:
            out = {
                'ok': True,
                'version': PRODUCT_VERSION,
                'engine_version': st.engine_version,
                'build_id': st.build_id,
                'python': f'{sys.version_info[0]}.{sys.version_info[1]}.{sys.version_info[2]}',
            }
except Exception as exc:
    out = {'ok': False, 'reason': f'{type(exc).__name__}:{exc}'}
print(json.dumps(out))
"@
    try {
        $raw = & $VenvPython -c $verifyScript 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $raw) {
            return @{ ok = $false; reason = "probe_exec_failed" }
        }
        return ($raw | ConvertFrom-Json)
    } catch {
        return @{ ok = $false; reason = $_.Exception.Message }
    }
}

# --- Main ---
if (-not $VenvPath) {
    $VenvPath = Join-Path $PSScriptRoot ".venv"
}
$venvPython = Join-Path $VenvPath "Scripts\python.exe"
$guiExe = Join-Path $VenvPath "Scripts\excellens-gui.exe"

$reuseOk = $false
if (-not $Reinstall -and (Test-Path -LiteralPath $venvPython -PathType Leaf) -and (Test-Path -LiteralPath $guiExe -PathType Leaf)) {
    $venvPyInfo = Test-SupportedPython $venvPython
    if ($null -ne $venvPyInfo) {
        $envCheck = Verify-InstalledEnvironment $venvPython
        if ($envCheck.ok) {
            Write-Step "Reusing verified ExcelLens v$($envCheck.version) environment (CPython $($envCheck.python), native engine $($envCheck.engine_version))."
            $reuseOk = $true
        }
    }
}

if (-not $reuseOk) {
    $pyInfo = Resolve-SupportedPython $PythonPath
    Write-Step "Detected supported interpreter: CPython $($pyInfo.major).$($pyInfo.minor).$($pyInfo.micro) x64 ($($pyInfo.abi))."

    $whlDir = Resolve-WheelhousePath $Wheelhouse
    Write-Step "Using offline wheelhouse: $whlDir"
    Verify-WheelhouseIntegrity -WhlDir $whlDir -AbiTag $pyInfo.abi

    if ($Reinstall -and (Test-Path -LiteralPath $VenvPath)) {
        Write-Step "Removing previous virtual environment..."
        Remove-Item -LiteralPath $VenvPath -Recurse -Force
    }

    if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
        Write-Step "Creating isolated virtual environment at '$VenvPath'..."
        & $pyInfo.exe -m venv $VenvPath
        if ($LASTEXITCODE -ne 0) {
            Fail-Actionable "Failed to create virtual environment." "Command '$($pyInfo.exe) -m venv $VenvPath' exited with code $LASTEXITCODE."
        }
    }

    Write-Step "Installing ExcelLens v$AppVersion exclusively from local wheelhouse (offline)..."
    & $venvPython -m pip install --no-index --find-links $whlDir --only-binary=:all: --no-build-isolation --disable-pip-version-check "excellens==$AppVersion"
    if ($LASTEXITCODE -ne 0) {
        Fail-Actionable "Offline installation failed." "pip could not install excellens==$AppVersion from '$whlDir' for $($pyInfo.abi). Ensure all required wheels for $($pyInfo.abi) are present."
    }

    Write-Step "Verifying installed dependencies and native Rust engine identity..."
    $postCheck = Verify-InstalledEnvironment $venvPython
    if (-not $postCheck.ok) {
        Fail-Actionable "Native engine initialization failed (Python Mode fallback blocked)." "Verification failed with reason: $($postCheck.reason). Ensure the compatible excellens_native-$NativeVersion-$($pyInfo.abi)-$($pyInfo.abi)-win_amd64.whl is installed."
    }
    Write-Step "Verified ExcelLens v$($postCheck.version) with native engine $($postCheck.engine_version) ($($postCheck.build_id))."
}

if ($NoLaunch) {
    Write-Step "Verification complete (-NoLaunch specified)."
    exit 0
}

if (-not (Test-Path -LiteralPath $guiExe -PathType Leaf)) {
    Fail-Actionable "excellens-gui entry point not found." "Expected '$guiExe' to exist after installation."
}

$launchArgs = @("--lang", $Lang)
if ($Workbook) {
    $launchArgs = @($Workbook) + $launchArgs
}

Write-Step "Launching ExcelLens GUI..."
Start-Process -FilePath $guiExe -ArgumentList $launchArgs
