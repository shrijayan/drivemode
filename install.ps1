# Handsfree installer for Windows (PowerShell):
#   irm https://raw.githubusercontent.com/shrijayan/handsfree/main/install.ps1 | iex
# Installs uv (if missing) and handsfree, then starts the guided setup.
$ErrorActionPreference = "Stop"

$Package = if ($env:HANDSFREE_PACKAGE) { $env:HANDSFREE_PACKAGE } else { "git+https://github.com/shrijayan/handsfree" }

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv, the Python tool installer (https://docs.astral.sh/uv/)..."
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

Write-Host "Installing Handsfree..."
uv tool install --force $Package
$Bin = Join-Path (uv tool dir --bin) "handsfree.exe"
& $Bin setup
