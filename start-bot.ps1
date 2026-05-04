param(
  [string]$Log = ".\_debug\run_live.log"
)

Set-Location "C:\binance-bot"

# Aktivera venv
& ".\.venv\Scripts\Activate.ps1" | Out-Null

# Skapa _debug om den saknas
if (-not (Test-Path ".\_debug")) { New-Item -ItemType Directory -Path ".\_debug" | Out-Null }

# Starta boten (detta BLOCKAR terminalen, precis som när du kör python direkt)
& ".\.venv\Scripts\python.exe" -m src.main 2>&1 | Tee-Object -FilePath $Log
