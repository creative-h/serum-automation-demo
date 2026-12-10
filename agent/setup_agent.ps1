param(
    [int]$Port = 8765
)

$ErrorActionPreference = "Stop"
$AgentDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $AgentDir

Write-Host "=== 1. Creating Python virtual environment ===" -ForegroundColor Cyan
if (Get-Command py -ErrorAction SilentlyContinue) {
    py -3.12 -m venv .venv
} else {
    python -m venv .venv
}

$VenvPython = Join-Path $AgentDir ".venv\Scripts\python.exe"
& $VenvPython -m pip install --upgrade pip
& $VenvPython -m pip install -r (Join-Path $AgentDir "requirements.txt")

Write-Host "=== 2. Creating .env if missing ===" -ForegroundColor Cyan
$EnvFile = Join-Path $AgentDir ".env"
if (-not (Test-Path $EnvFile)) {
    $Bytes = New-Object byte[] 24
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($Bytes)
    $ApiKey = [Convert]::ToBase64String($Bytes).Replace("+", "-").Replace("/", "_").TrimEnd("=")

    @(
        "AGENT_API_KEY=$ApiKey"
        "AGENT_HOST=0.0.0.0"
        "AGENT_PORT=$Port"
        "SMS_EXE_PATH=E:\Virendra_E\Stock Management System_Shanti\StockManagementSystem\bin\Release\StockManagementSystem.exe"
        "SMS_USER="
        "SMS_PASS="
    ) | Set-Content -Path $EnvFile -Encoding UTF8

    Write-Host "Generated AGENT_API_KEY: $ApiKey" -ForegroundColor Green
} else {
    Write-Host ".env already exists; keeping existing configuration." -ForegroundColor Yellow
    Get-Content $EnvFile | Where-Object { $_ -like "AGENT_API_KEY=*" }
}

Write-Host "=== 3. Configuring Windows Firewall (TCP $Port) ===" -ForegroundColor Cyan
$RuleName = "StockAutomationAgent-$Port"
try {
    $ExistingRule = Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue
    if (-not $ExistingRule) {
        New-NetFirewallRule -DisplayName $RuleName -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow -ErrorAction Stop | Out-Null
        Write-Host "Firewall rule '$RuleName' created." -ForegroundColor Green
    } else {
        Write-Host "Firewall rule '$RuleName' already exists." -ForegroundColor Yellow
    }
} catch {
    Write-Host "Could not add firewall rule (run PowerShell as Administrator if needed):" -ForegroundColor Yellow
    Write-Host "New-NetFirewallRule -DisplayName '$RuleName' -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow"
}

Write-Host "=== 4. Target Desktop IPv4 Addresses ===" -ForegroundColor Cyan
Get-NetIPAddress -AddressFamily IPv4 |
    Where-Object { $_.IPAddress -ne "127.0.0.1" -and $_.PrefixOrigin -ne "WellKnown" } |
    Select-Object InterfaceAlias, IPAddress |
    Format-Table -AutoSize

Write-Host "One-time setup complete. Next run: .\start_agent.ps1" -ForegroundColor Green
