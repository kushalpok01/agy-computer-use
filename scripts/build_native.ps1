#Requires -Version 5.1
[CmdletBinding()]
param(
    [ValidateSet("Release", "Debug")]
    [string]$Configuration = "Release",
    [switch]$Clean,
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$NativeDir = Join-Path $RepoRoot "native"
$BuildDir = Join-Path $NativeDir "build"
$OutBin = Join-Path $RepoRoot "bin\agy-computer-use.exe"
$TestExe = Join-Path $BuildDir "test_native.exe"

if ($Clean -and (Test-Path $BuildDir)) {
    Write-Host "Cleaning $BuildDir ..."
    Remove-Item -Recurse -Force $BuildDir
}

# Locate vcvars64.bat
$VcVarsCandidates = @(
    "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat",
    "C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat",
    "C:\Program Files\Microsoft Visual Studio\2022\Professional\VC\Auxiliary\Build\vcvars64.bat",
    "C:\Program Files\Microsoft Visual Studio\2022\Enterprise\VC\Auxiliary\Build\vcvars64.bat"
)
$VcVars = $VcVarsCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $VcVars) {
    throw "Could not locate vcvars64.bat. Install Visual Studio 2022 Build Tools with C++ workload."
}

# Locate cmake.exe
$CMakeExe = "C:\Program Files\CMake\bin\cmake.exe"
if (-not (Test-Path $CMakeExe)) {
    $cmd = Get-Command cmake -ErrorAction SilentlyContinue
    if ($cmd) { $CMakeExe = $cmd.Source } else { throw "Could not locate cmake.exe." }
}

# Locate ninja.exe
$NinjaExe = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links\ninja.exe"
if (-not (Test-Path $NinjaExe)) {
    $cmd = Get-Command ninja -ErrorAction SilentlyContinue
    if ($cmd) { $NinjaExe = $cmd.Source } else { throw "Could not locate ninja.exe." }
}

Write-Host "Using vcvars64: $VcVars"
Write-Host "Using cmake:    $CMakeExe"
Write-Host "Using ninja:    $NinjaExe"
Write-Host "Configuration:  $Configuration"

$CmdLine = "`"$VcVars`" && `"$CMakeExe`" -S `"$NativeDir`" -B `"$BuildDir`" -G Ninja -DCMAKE_BUILD_TYPE=$Configuration -DCMAKE_MAKE_PROGRAM=`"$NinjaExe`" && `"$CMakeExe`" --build `"$BuildDir`""
& cmd.exe /c $CmdLine
if ($LASTEXITCODE -ne 0) {
    throw "Native C++ build failed with exit code $LASTEXITCODE."
}

if (-not (Test-Path $OutBin)) {
    throw "Expected output binary not found at $OutBin"
}

$BinInfo = Get-Item $OutBin
Write-Host ("Built {0} ({1:N0} bytes)" -f $BinInfo.FullName, $BinInfo.Length)

if (-not $SkipTests) {
    if (-not (Test-Path $TestExe)) {
        throw "Expected test binary not found at $TestExe"
    }
    Write-Host "Running $TestExe ..."
    & $TestExe
    if ($LASTEXITCODE -ne 0) {
        throw "test_native.exe failed with exit code $LASTEXITCODE."
    }
}
