import time
from typing import Any, Dict, List

from .logger import get_logger

_MAX_RETRIES = 3


def _with_retries(action_name: str, func, *args, **kwargs):
    logger = get_logger("market_data")
    delay = 1.0
    for attempt in range(1, _MAX_RETRIES + 1):
        try:
            return func(*args, **kwargs)
        except Exception as exc:
            logger.error(
                "%s failed (attempt %s/%s): %s",
                action_name,
                attempt,
                _MAX_RETRIES,
                exc,
            )
            if attempt >= _MAX_RETRIES:
                raise
            logger.warning("Retrying %s in %.1fs", action_name, delay)
            time.sleep(delay)
            delay *= 2


def get_last_price(client, symbol: str) -> float:
    """Return the latest price for the symbol."""
    data = _with_retries("get_last_price", client.get_symbol_ticker, symbol=symbol)
    return float(data["price"])


def get_klines(
    client,
    symbol: str,
    interval: str = "1m",
    limit: int = 200,
) -> List[Dict[str, Any]]:
    """Return klines as a list of dicts with OHLCV and close_time."""
    raw = _with_retries(
        "get_klines",
        client.get_klines,
        symbol=symbol,
        interval=interval,
        limit=limit,
    )
    candles: List[Dict[str, Any]] = []
    for kline in raw:
        candles.append(
            {
                "open": float(kline[1]),
                "high": float(kline[2]),
                "low": float(kline[3]),
                "close": float(kline[4]),
                "volume": float(kline[5]),
                "close_time": int(kline[6]),
            }
        )
    return candles
