from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN


@dataclass
class ExchangeFilters:
    tick_size: Decimal
    step_size: Decimal
    min_qty: Decimal
    min_notional: Decimal | None

    def round_price(self, price: float) -> float:
        return float(_round_down(Decimal(str(price)), self.tick_size))

    def round_qty(self, qty: float) -> float:
        rounded = _round_down(Decimal(str(qty)), self.step_size)
        if rounded < self.min_qty:
            return 0.0
        return float(rounded)

    def validate_notional(self, price: float, qty: float) -> bool:
        if self.min_notional is None:
            return True
        notional = Decimal(str(price)) * Decimal(str(qty))
        return notional >= self.min_notional


def load_exchange_filters(client, symbol: str, logger) -> ExchangeFilters:
    info = client.get_symbol_info(symbol)
    if info is None:
        raise ValueError(f"No exchange info found for symbol '{symbol}'")
    filters = {f["filterType"]: f for f in info.get("filters", [])}

    price_filter = filters.get("PRICE_FILTER", {})
    lot_filter = filters.get("LOT_SIZE", {})
    min_notional_filter = filters.get("MIN_NOTIONAL", {})

    tick_size = Decimal(price_filter.get("tickSize", "0.01"))
    step_size = Decimal(lot_filter.get("stepSize", "0.000001"))
    min_qty = Decimal(lot_filter.get("minQty", "0.0"))
    min_notional_value = min_notional_filter.get("minNotional")
    min_notional = Decimal(min_notional_value) if min_notional_value else None

    logger.info(
        "Exchange filters: tickSize=%s stepSize=%s minQty=%s minNotional=%s",
        tick_size,
        step_size,
        min_qty,
        min_notional if min_notional is not None else "n/a",
    )

    return ExchangeFilters(
        tick_size=tick_size,
        step_size=step_size,
        min_qty=min_qty,
        min_notional=min_notional,
    )


def _round_down(value: Decimal, step: Decimal) -> Decimal:
    if step == 0:
        return value
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step
