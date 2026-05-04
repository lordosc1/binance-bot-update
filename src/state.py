from dataclasses import dataclass
from typing import Optional


@dataclass
class BotState:
    position_qty: float = 0.0
    avg_entry_price: float = 0.0
    realized_pnl: float = 0.0
    last_trade_time_unix: int = 0
    last_signal: str = ""
    last_action: str = ""
    open_order_id: Optional[int] = None
    open_client_order_id: Optional[str] = None
    open_order_side: Optional[str] = None
    open_order_created_unix: int = 0
    last_fill_time_iso: Optional[str] = None
    last_price: Optional[float] = None
    last_fill_price: float = 0.0
    position_open_unix: int = 0
    start_time_unix: int = 0
    report_printed: bool = False
    force_exit_last_action_unix: int = 0
    force_exit_cooldown_until_unix: int = 0
    last_block_reason: str = ""
    last_block_log_unix: int = 0
    last_cooldown_log_unix: int = 0


def state_summary(state: BotState) -> str:
    return (
        "price={price} pos_qty={pos_qty} avg_entry={avg_entry} pnl={pnl} "
        "open_order_id={open_order_id} last_signal={last_signal} last_action={last_action}"
    ).format(
        price="n/a" if state.last_price is None else f"{state.last_price:.4f}",
        pos_qty=f"{state.position_qty:.6f}",
        avg_entry=f"{state.avg_entry_price:.4f}",
        pnl=f"{state.realized_pnl:.2f}",
        open_order_id="n/a" if state.open_order_id is None else str(state.open_order_id),
        last_signal=state.last_signal or "n/a",
        last_action=state.last_action or "n/a",
    )
