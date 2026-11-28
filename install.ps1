# Drivemode installer for Windows (PowerShell):
#   irm https://raw.githubusercontent.com/shrijayan/drivemode/main/install.ps1 | iex
# Installs uv (if missing) and drivemode, then starts the guided setup.
$ErrorActionPreference = "Stop"

$Package = if ($env:DRIVEMODE_PACKAGE) { $env:DRIVEMODE_PACKAGE } else { "git+https://github.com/shrijayan/drivemode" }

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv, the Python tool installer (https://docs.astral.sh/uv/)..."
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

Write-Host "Installing Drivemode..."
uv tool install --force $Package
$Bin = Join-Path (uv tool dir --bin) "drivemode.exe"
& $Bin setup
