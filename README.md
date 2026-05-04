# Binance Bot (Python)

En enkel skelett-bot för Binance, redo att byggas ut i VS Code.

## Körning i VS Code (testnet först)
1. Installera Python och markera "Add to PATH" under installationen.
2. Skapa `.env` från `.env.example` och ange testnet-nycklar.
3. Kör VS Code-tasks i ordning:
   - `Tasks: Run Task` -> `Create venv`
   - `Tasks: Run Task` -> `Install deps`
   - `Tasks: Run Task` -> `Run bot`

Testnet är påslaget som standard. Byt `BINANCE_TESTNET` till `false` när du är redo för live.

## Safety acceptance tests (testnet)
1. `.\.venv\Scripts\Activate.ps1`
2. `python -m py_compile src\main.py`
3. `$env:BINANCE_TESTNET="true"; $env:CYCLE_MODE="true"; python -m src.main`

Manual tests:
T1) Restart while TP open: confirm no extra BUY
T2) Timeout while TP open: confirm TP cancelled + position closed
T3) Corrupt state vs balance: set state.position_qty=0 while having balance>0; restart; confirm bot adopts position and does NOT BUY more
