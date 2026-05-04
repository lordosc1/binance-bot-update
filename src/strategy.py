from typing import Dict, List, Optional

from .market_data import get_klines


_MIN_CLOSED_CANDLES = 30
_SELL_BREAKDOWN_BPS = 5.0 / 10000.0
_BUY_BREAKOUT_BPS = 5.0 / 10000.0
_BUY_PULLBACK_TOLERANCE_BPS = 20.0 / 10000.0


def generate_signal(client, symbol: str, candles: Optional[List[Dict[str, float]]] = None) -> Dict[str, str]:
    if candles is None:
        candles = get_klines(client, symbol, interval="1m", limit=200)

    # Exclude the latest in-progress candle to only use fully closed candles.
    closed = candles[:-1] if len(candles) > 1 else []
    debug_flags = {
        "enough_candles": len(closed) >= _MIN_CLOSED_CANDLES,
        "has_two_swing_lows": False,
        "soft_pullback_ok": False,
        "bullish_candle_ok": False,
        "close_above_prev_high_ok": False,
        "sell_breakdown_triggered": False,
        "bearish_engulfing_triggered": False,
    }
    if len(closed) < _MIN_CLOSED_CANDLES:
        last_price = float(candles[-1]["close"]) if candles else 0.0
        return {
            "signal": "STAND_ASIDE",
            "price": last_price,
            "reason": "not enough closed candles",
            "debug_reason": "insufficient_history",
            "debug_flags": debug_flags,
        }

    try:
        opens = [float(k["open"]) for k in closed]
        highs = [float(k["high"]) for k in closed]
        lows = [float(k["low"]) for k in closed]
        closes = [float(k["close"]) for k in closed]
    except (KeyError, TypeError, ValueError):
        last_price = float(candles[-1]["close"]) if candles else 0.0
        return {
            "signal": "STAND_ASIDE",
            "price": last_price,
            "reason": "invalid candle format",
            "debug_reason": "invalid_candle_format",
            "debug_flags": debug_flags,
        }

    swing_highs: List[tuple[int, float]] = []
    swing_lows: List[tuple[int, float]] = []
    for i in range(1, len(closed) - 1):
        if highs[i] > highs[i - 1] and highs[i] > highs[i + 1]:
            swing_highs.append((i, highs[i]))
        if lows[i] < lows[i - 1] and lows[i] < lows[i + 1]:
            swing_lows.append((i, lows[i]))

    last_close = closes[-1]
    debug_flags["has_two_swing_lows"] = len(swing_lows) >= 2
    if len(swing_lows) < 2:
        return {
            "signal": "STAND_ASIDE",
            "price": last_close,
            "reason": "insufficient confirmed swings",
            "debug_reason": "no_two_swing_lows",
            "debug_flags": debug_flags,
        }

    prev_swing_low = swing_lows[-2][1]
    latest_swing_low = swing_lows[-1][1]

    higher_low_structure = latest_swing_low >= prev_swing_low
    latest_candle_low = lows[-1]
    soft_pullback_ok = latest_candle_low >= (
        prev_swing_low * (1.0 - _BUY_PULLBACK_TOLERANCE_BPS)
    )
    debug_flags["soft_pullback_ok"] = soft_pullback_ok
    bullish_structure = False
    if len(swing_highs) >= 2:
        prev_swing_high = swing_highs[-2][1]
        latest_swing_high = swing_highs[-1][1]
        bullish_structure = latest_swing_high > prev_swing_high and higher_low_structure
    elif len(swing_highs) == 1:
        bullish_structure = higher_low_structure
    debug_flags["bullish_structure_ok"] = bullish_structure

    latest_open = opens[-1]
    prior_high = highs[-2]
    prior_open = opens[-2]
    prior_close = closes[-2]
    prior_low = lows[-2]

    close_below_swing_low = last_close < (latest_swing_low * (1.0 - _SELL_BREAKDOWN_BPS))
    bearish_engulfing = (
        prior_close > prior_open
        and last_close < latest_open
        and latest_open >= prior_close
        and last_close <= prior_open
    )
    engulfing_breakdown = bearish_engulfing and last_close < prior_low
    sell_signal = close_below_swing_low or engulfing_breakdown
    debug_flags["sell_breakdown_triggered"] = close_below_swing_low
    debug_flags["bearish_engulfing_triggered"] = engulfing_breakdown
    sell_reason = (
        "close below confirmed swing low by 5bps"
        if close_below_swing_low
        else "bearish engulfing with close below prior low"
    )

    breakout_ok = last_close > (prior_close * 1.0003)
    bullish_close = last_close >= latest_open
    debug_flags["close_above_prev_high_ok"] = breakout_ok
    debug_flags["bullish_candle_ok"] = bullish_close
    buy_signal = bullish_structure and soft_pullback_ok and breakout_ok

    if buy_signal:
        return {
            "signal": "BUY",
            "price": last_close,
            "reason": "soft pullback + 1bp break above prior high",
            "debug_reason": "buy_confirmed",
            "debug_flags": debug_flags,
        }
    if sell_signal:
        return {
            "signal": "SELL",
            "price": last_close,
            "reason": sell_reason,
            "debug_reason": "sell_breakdown",
            "debug_flags": debug_flags,
        }
    if bullish_structure and not sell_signal:
        return {
            "signal": "HOLD",
            "price": last_close,
            "reason": "bullish structure intact; no sell trigger",
            "debug_reason": "hold_bullish_structure_intact",
            "debug_flags": debug_flags,
        }
    if not bullish_structure:
        debug_reason = "bullish_structure_not_confirmed"
    elif not soft_pullback_ok:
        debug_reason = "pullback_too_deep"
    elif not bullish_close:
        debug_reason = "latest_candle_not_bullish"
    elif not breakout_ok:
        debug_reason = "close_not_above_prev_high"
    else:
        debug_reason = "stand_aside_no_edge"
    return {
        "signal": "STAND_ASIDE",
        "price": last_close,
        "reason": "structure unclear",
        "debug_reason": debug_reason,
        "debug_flags": debug_flags,
    }
