import os
import sys

from dotenv import load_dotenv
from binance.client import Client


def main() -> int:
    load_dotenv()
    api_key = os.getenv("BINANCE_API_KEY")
    api_secret = os.getenv("BINANCE_API_SECRET")
    if not api_key or not api_secret:
        print(
            "Missing BINANCE_API_KEY or BINANCE_API_SECRET in environment.",
            file=sys.stderr,
        )
        return 1

    client = Client(api_key, api_secret, testnet=True)

    try:
        orders = client.get_open_orders(symbol="BTCUSDT")
    except Exception as exc:
        print(f"Failed to fetch open orders: {exc}", file=sys.stderr)
        return 1

    print("Open orders for BTCUSDT:")
    if not orders:
        print("  (none)")
    else:
        for order in orders:
            order_id = order.get("orderId")
            side = order.get("side")
            price = order.get("price")
            status = order.get("status")
            orig_qty = order.get("origQty")
            executed_qty = order.get("executedQty")
            print(
                f"  orderId={order_id} side={side} price={price} "
                f"status={status} origQty={orig_qty} executedQty={executed_qty}"
            )

    try:
        account = client.get_account()
    except Exception as exc:
        print(f"Failed to fetch account info: {exc}", file=sys.stderr)
        return 1

    btc_balance = next(
        (bal for bal in account.get("balances", []) if bal.get("asset") == "BTC"),
        None,
    )
    if btc_balance is None:
        print("BTC balance not found in account balances.")
        return 1

    print(
        "BTC balance:",
        f"free={btc_balance.get('free')} locked={btc_balance.get('locked')}",
    )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
