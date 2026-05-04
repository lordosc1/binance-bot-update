from src.execution import ExecutionService
from src.config import get_settings

settings = get_settings()
ex = ExecutionService(s)

bal = ex.client.get_asset_balance(asset="BTC")
qty = float(bal["free"])
print("BTC free =", qty)

if qty > 0:
    ex.place_market_sell(s.symbol, qty)
    print("SENT market sell for", qty)
else:
    print("Nothing to sell")
