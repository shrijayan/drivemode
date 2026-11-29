# Handsfri installer for Windows (PowerShell):
#   irm https://raw.githubusercontent.com/shrijayan/handsfri/main/install.ps1 | iex
# Installs uv (if missing) and handsfri, then starts the guided setup.
$ErrorActionPreference = "Stop"

$Repo = "https://github.com/shrijayan/handsfri"
if ($env:HANDSFRI_PACKAGE) {
    $Package = $env:HANDSFRI_PACKAGE
} else {
    # The latest release; before the first release GitHub answers 404 and main is used.
    try {
        $Tag = (Invoke-RestMethod -Uri "https://api.github.com/repos/shrijayan/handsfri/releases/latest").tag_name
        $Package = "git+$Repo@$Tag"
    } catch {
        if ($_.Exception.Response.StatusCode.value__ -ne 404) { throw }
        Write-Host "No release published yet; installing the latest code."
        $Package = "git+$Repo"
    }
}

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv, the Python tool installer (https://docs.astral.sh/uv/)..."
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

Write-Host "Installing Handsfri..."
uv tool install --force $Package
$Bin = Join-Path (uv tool dir --bin) "handsfri.exe"
& $Bin setup
