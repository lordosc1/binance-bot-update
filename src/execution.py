import time
from decimal import Decimal, ROUND_DOWN
from typing import Any, Dict

from binance.exceptions import BinanceAPIException

from .binance_client import now_ms
from .config import Settings
from .time_sync import compute_time_offset_ms

_MAX_RETRIES = 3


def _floor_to_step(value: Decimal, step: Decimal) -> Decimal:
    if step == 0:
        return value
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def format_qty(qty: object, step_size: object) -> str:
    """
    Floor qty to step_size and return a non-scientific string.
    Example: format_qty(9e-05, 1e-05) -> '0.00009'
    """
    qty_dec = Decimal(str(qty))
    step_dec = Decimal(str(step_size)) if step_size not in (None, "") else Decimal("0")
    rounded = _floor_to_step(qty_dec, step_dec) if step_dec != 0 else qty_dec
    text = format(rounded, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


class ExecutionService:
    """Send orders with retry logic and optional dry-run mode."""

    _DRY_RUN_AUTO_FILL_MS = 3000

    def __init__(self, client, logger, settings: Settings) -> None:
        self.client = client
        self.logger = logger
        self.settings = settings
        self._dry_run_orders: Dict[int, Dict[str, Any]] = {}
        self._dry_run_next_id = int(time.time() * 1000)
        self._tick_size: Decimal | None = None
        self._step_size: Decimal | None = None

    def set_symbol_filters(self, tick_size: str, step_size: str) -> None:
        # Store as Decimal for safe math.
        self._tick_size = Decimal(str(tick_size))
        self._step_size = Decimal(str(step_size))

    def _fmt_decimal(self, value: object) -> str:
        """Return a non-scientific decimal string for Binance."""
        dec = Decimal(str(value))
        text = format(dec, "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text

    def _round_price(self, price: float) -> Decimal:
        if self._tick_size is None or self._tick_size == 0:
            return Decimal(str(price))
        dec = Decimal(str(price))
        return (dec / self._tick_size).to_integral_value(rounding=ROUND_DOWN) * self._tick_size

    def _get_base_asset(self, symbol: str) -> str:
        for suffix in ("USDT", "USDC", "BUSD"):
            if symbol.endswith(suffix):
                return symbol[: -len(suffix)]
        return symbol[:-3]

    def _cap_sell_qty(self, symbol: str, qty: Decimal) -> Decimal:
        # Safety: never sell more than free balance.
        try:
            base = self._get_base_asset(symbol)
            bal = self.client.get_asset_balance(asset=base) or {}
            free = Decimal(str(bal.get("free", "0")))
        except Exception:
            free = Decimal("0")

        return min(free, qty)

    def _log_formatted_qty(self, formatted_qty: str, raw_qty: Decimal) -> None:
        step_text = self._fmt_decimal(self._step_size) if self._step_size is not None else "n/a"
        self.logger.info(
            "formatted_qty=%s raw_qty=%s stepSize=%s",
            formatted_qty,
            self._fmt_decimal(raw_qty),
            step_text,
        )

    def place_limit_buy(self, symbol: str, qty: float, price: float) -> Dict[str, Any]:
        raw_qty = Decimal(str(qty))
        rounded_price = self._round_price(price)
        return self._place_limit(symbol, raw_qty, rounded_price, side="BUY")

    def place_limit_sell(self, symbol: str, qty: float, price: float) -> Dict[str, Any]:
        raw_qty = Decimal(str(qty))
        if not self.settings.dry_run:
            raw_qty = self._cap_sell_qty(symbol, raw_qty)
        rounded_price = self._round_price(price)
        return self._place_limit(symbol, raw_qty, rounded_price, side="SELL")

    def place_market_buy(self, symbol: str, qty: float) -> Dict[str, Any]:
        return self._place_market(symbol, Decimal(str(qty)), side="BUY")

    def place_market_sell(self, symbol: str, qty: float) -> Dict[str, Any]:
        raw_qty = Decimal(str(qty))
        if not self.settings.dry_run:
            raw_qty = self._cap_sell_qty(symbol, raw_qty)
        return self._place_market(symbol, raw_qty, side="SELL")

    def cancel_order(self, symbol: str, order_id: int) -> Dict[str, Any]:
        action = "cancel_order"
        if self.settings.dry_run:
            self.logger.info("DRY_RUN %s: symbol=%s order_id=%s", action, symbol, order_id)
            order = self._dry_run_orders.get(order_id)
            if order is None:
                order = {
                    "symbol": symbol,
                    "orderId": order_id,
                    "status": "CANCELED",
                    "dryRun": True,
                }
            else:
                order = dict(order)
                order["status"] = "CANCELED"
            self._dry_run_orders[order_id] = order
            return order
        return self._with_retries(action, self.client.cancel_order, symbol=symbol, orderId=order_id)

    def get_order(self, symbol: str, order_id: int) -> Dict[str, Any]:
        action = "get_order"
        if self.settings.dry_run:
            self.logger.info("DRY_RUN %s: symbol=%s order_id=%s", action, symbol, order_id)
            order = self._dry_run_orders.get(order_id)
            if order is None:
                return {
                    "symbol": symbol,
                    "orderId": order_id,
                    "status": "NEW",
                    "dryRun": True,
                }
            if order.get("status") == "NEW":
                created_ms = int(order.get("createdAtMs") or 0)
                now_ms = int(time.time() * 1000)
                if created_ms and (now_ms - created_ms) >= self._DRY_RUN_AUTO_FILL_MS:
                    order = dict(order)
                    order["status"] = "FILLED"
                    order["executedQty"] = order.get("origQty", "0")
                    try:
                        order["cummulativeQuoteQty"] = str(
                            float(order.get("origQty", "0")) * float(order.get("price", "0"))
                        )
                    except (TypeError, ValueError):
                        pass
                    self._dry_run_orders[order_id] = order
                    return dict(order)
            # If we return FILLED for a dry-run order, persist that state so it no longer
            # appears in get_open_orders (which filters on status == "NEW").
            if order.get("status") == "FILLED":
                self._dry_run_orders[order_id] = dict(order)
            return dict(order)
        return self._with_retries(action, self.client.get_order, symbol=symbol, orderId=order_id)

    def get_order_by_client_id(self, symbol: str, client_order_id: str) -> Dict[str, Any]:
        action = "get_order_by_client_id"
        if self.settings.dry_run:
            self.logger.info("DRY_RUN %s: symbol=%s client_order_id=%s", action, symbol, client_order_id)
            # Find the latest matching order for this symbol/clientOrderId
            matches = [
                (oid, o) for (oid, o) in self._dry_run_orders.items()
                if o.get("symbol") == symbol and o.get("clientOrderId") == client_order_id
            ]
            if not matches:
                return {"symbol": symbol, "clientOrderId": client_order_id, "status": "NEW", "dryRun": True}

            oid, order = max(matches, key=lambda t: int(t[0]))
            order = dict(order)
            return dict(order)
        return self._with_retries(
            action,
            self.client.get_order,
            symbol=symbol,
            origClientOrderId=client_order_id,
        )

    def get_open_orders(self, symbol: str) -> list[Dict[str, Any]]:
        action = "get_open_orders"
        if self.settings.dry_run:
            self.logger.info("DRY_RUN %s: symbol=%s", action, symbol)
            return [
                dict(order)
                for order in self._dry_run_orders.values()
                if order.get("status") == "NEW" and order.get("symbol") == symbol
            ]
        return self._with_retries(action, self.client.get_open_orders, symbol=symbol)

    def _place_limit(
        self, symbol: str, qty: Decimal, price: Decimal, side: str
    ) -> Dict[str, Any]:
        formatted_qty = format_qty(qty, self._step_size)
        self._log_formatted_qty(formatted_qty, qty)
        if Decimal(formatted_qty) <= 0:
            raise RuntimeError(
                f"Order blocked: formatted_qty={formatted_qty} raw_qty={qty}"
            )
        payload = {
            "symbol": symbol,
            "side": side,
            "type": "LIMIT",
            "timeInForce": "GTC",
            "quantity": formatted_qty,
            "price": self._fmt_decimal(price),
        }
        action = f"place_limit_{side.lower()}"
        if self.settings.dry_run:
            self.logger.info("DRY_RUN %s: %s", action, payload)
            return self._fake_order(symbol, side, formatted_qty, self._fmt_decimal(price))

        self.logger.info("Placing order: %s", payload)
        return self._place_new_order_with_retries(action, payload)

    def _place_market(self, symbol: str, qty: Decimal, side: str) -> Dict[str, Any]:
        formatted_qty = format_qty(qty, self._step_size)
        self._log_formatted_qty(formatted_qty, qty)
        if Decimal(formatted_qty) <= 0:
            raise RuntimeError(
                f"Order blocked: formatted_qty={formatted_qty} raw_qty={qty}"
            )
        payload = {
            "symbol": symbol,
            "side": side,
            "type": "MARKET",
            "quantity": formatted_qty,
        }
        action = f"place_market_{side.lower()}"
        if self.settings.dry_run:
            self.logger.info("DRY_RUN %s: %s", action, payload)
            return self._fake_order(
                symbol,
                side,
                formatted_qty,
                "0",
                order_type="MARKET",
                status="FILLED",
            )

        self.logger.info("Placing order: %s", payload)
        return self._place_new_order_with_retries(action, payload)

    def _place_new_order_with_retries(self, action_name: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        delay = 1.0
        for attempt in range(1, _MAX_RETRIES + 1):
            try:
                return self._new_order_with_time_sync(payload)
            except Exception as exc:
                self.logger.error(
                    "%s failed (attempt %s/%s): %s",
                    action_name,
                    attempt,
                    _MAX_RETRIES,
                    exc,
                )
                if attempt >= _MAX_RETRIES:
                    raise
                self.logger.warning("Retrying %s in %.1fs", action_name, delay)
                time.sleep(delay)
                delay *= 2

    def _new_order_with_time_sync(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        try:
            payload["timestamp"] = now_ms(self.client)
            payload["recvWindow"] = self.settings.recv_window_ms
            self.logger.info(
                "Sending order timestamp=%s recvWindow=%s",
                payload["timestamp"],
                payload["recvWindow"],
            )
            return self.client.create_order(**payload)
        except BinanceAPIException as exc:
            if exc.code == -1021:
                self.logger.warning("Timestamp error (-1021). Resyncing Binance time and retrying.")
                self.client._time_offset_ms = compute_time_offset_ms(self.client, self.logger)
                time.sleep(0.2)
                self.logger.warning("timestamp retry with fresh timestamp")
                payload["timestamp"] = now_ms(self.client)
                payload["recvWindow"] = self.settings.recv_window_ms
                return self.client.create_order(**payload)
            raise

    def _fake_order(
        self,
        symbol: str,
        side: str,
        qty: object,
        price: object,
        *,
        order_type: str = "LIMIT",
        status: str = "NEW",
    ) -> Dict[str, Any]:
        self._dry_run_next_id += 1
        now_ms = int(time.time() * 1000)
        order_id = self._dry_run_next_id
        order = {
            "symbol": symbol,
            "orderId": order_id,
            "clientOrderId": f"DRY_RUN_{order_id}",
            "createdAtMs": now_ms,
            "transactTime": now_ms,
            "price": str(price),
            "origQty": str(qty),
            "executedQty": "0",
            "cummulativeQuoteQty": "0",
            "status": status,
            "timeInForce": "GTC",
            "type": order_type,
            "side": side,
            "dryRun": True,
        }
        self._dry_run_orders[order_id] = order
        return dict(order)

    def _with_retries(self, action_name: str, func, *args, **kwargs):
        delay = 1.0
        for attempt in range(1, _MAX_RETRIES + 1):
            try:
                return func(*args, **kwargs)
            except Exception as exc:
                self.logger.error(
                    "%s failed (attempt %s/%s): %s",
                    action_name,
                    attempt,
                    _MAX_RETRIES,
                    exc,
                )
                if attempt >= _MAX_RETRIES:
                    raise
                self.logger.warning("Retrying %s in %.1fs", action_name, delay)
                time.sleep(delay)
                delay *= 2


def _self_check_format_qty() -> None:
    assert format_qty(9e-05, 1e-05) == "0.00009"
    assert format_qty(5e-05, 1e-05) == "0.00005"


if __name__ == "__main__":
    _self_check_format_qty()
    print("format_qty self-check ok")
