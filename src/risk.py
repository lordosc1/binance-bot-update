class RiskManager:
    """Basic risk checks for order sizing and daily loss limits."""

    def __init__(
        self,
        max_order_usdt: float = 20.0,
        max_position_usdt: float = 50.0,
        max_daily_loss_usdt: float = 10.0,
        logger=None,
    ) -> None:
        self.max_order_usdt = max_order_usdt
        self.max_position_usdt = max_position_usdt
        self.max_daily_loss_usdt = max_daily_loss_usdt
        self.logger = logger

    def validate_order(
        self,
        side: str,
        price: float,
        qty: float,
        position_value: float,
        daily_pnl: float,
    ):
        order_value = price * qty
        projected_position = position_value
        if side.upper() == "BUY":
            projected_position += order_value
        elif side.upper() == "SELL":
            projected_position = max(position_value - order_value, 0.0)
        else:
            reason = f"Invalid side: {side}"
            self._log("warning", reason)
            return False, reason

        if order_value > self.max_order_usdt:
            reason = (
                f"Order value {order_value:.2f} exceeds max "
                f"{self.max_order_usdt:.2f}"
            )
            self._log("warning", reason)
            return False, reason

        if projected_position > self.max_position_usdt:
            reason = (
                f"Projected position {projected_position:.2f} exceeds max "
                f"{self.max_position_usdt:.2f}"
            )
            self._log("warning", reason)
            return False, reason

        if daily_pnl < -self.max_daily_loss_usdt:
            reason = (
                f"Daily PnL {daily_pnl:.2f} below -{self.max_daily_loss_usdt:.2f}"
            )
            self._log("warning", reason)
            return False, reason

        reason = "Risk checks passed"
        self._log(
            "info",
            f"{reason}: side={side} price={price:.4f} qty={qty:.6f} "
            f"order_value={order_value:.2f}",
        )
        return True, reason

    def _log(self, level: str, message: str) -> None:
        if not self.logger:
            return
        if level == "warning":
            self.logger.warning(message)
        else:
            self.logger.info(message)
