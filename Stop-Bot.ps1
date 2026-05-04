# Stop-Bot.ps1 (kompatibel med Windows PowerShell 5.1)
$ErrorActionPreference = "SilentlyContinue"

Write-Host "Stopping Binance bot..."

$procs = Get-CimInstance Win32_Process |
  Where-Object { $_.CommandLine -match "python\.exe.*-m\s+src\.main" }

if (-not $procs) {
  Write-Host "No running bot found."
  exit 0
}

foreach ($p in $procs) {
  Write-Host "Force killing PID $($p.ProcessId)"
  Stop-Process -Id $p.ProcessId -Force
}

Write-Host "Bot stopped."
