$ErrorActionPreference = "Stop"
$AgentDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RootDir = Split-Path -Parent $AgentDir
$VenvPython = Join-Path $AgentDir ".venv\Scripts\python.exe"

if (-not (Test-Path $VenvPython)) {
    throw "Virtual environment not found. Run .\setup_agent.ps1 first."
}

$Port = 8765
$EnvFile = Join-Path $AgentDir ".env"
if (Test-Path $EnvFile) {
    $PortLine = Get-Content $EnvFile | Where-Object { $_ -match "^AGENT_PORT=(\d+)" } | Select-Object -First 1
    if ($PortLine -match "^AGENT_PORT=(\d+)") {
        $Port = [int]$Matches[1]
    }
}

$env:PYTHONPATH = $RootDir
Set-Location $RootDir
Write-Host "Starting Stock Automation Agent on http://0.0.0.0:$Port ..." -ForegroundColor Cyan
& $VenvPython -m uvicorn agent.app:app --host 0.0.0.0 --port $Port
