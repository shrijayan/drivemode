# Voice Agent Bridge installer for Windows (PowerShell):
#   irm https://raw.githubusercontent.com/<owner>/voice-agent-bridge/main/install.ps1 | iex
# Installs uv (if missing) and voice-agent-bridge, then starts the guided setup.
$ErrorActionPreference = "Stop"

$Package = if ($env:VOICE_AGENT_BRIDGE_PACKAGE) { $env:VOICE_AGENT_BRIDGE_PACKAGE } else { "voice-agent-bridge" }

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv, the Python tool installer (https://docs.astral.sh/uv/)..."
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

Write-Host "Installing Voice Agent Bridge..."
uv tool install --force $Package
$Bin = Join-Path (uv tool dir --bin) "voice-agent-bridge.exe"
& $Bin setup
