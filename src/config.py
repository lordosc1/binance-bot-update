from dataclasses import dataclass
import os

from dotenv import load_dotenv

load_dotenv(override=True)

@dataclass(frozen=True)
class Settings:
    api_key: str
    api_secret: str
    testnet: bool
    symbol: str
    timeframe: str
    dry_run: bool
    manual_test_order: bool
    recv_window_ms: int
    time_sync_on_start: bool
    time_sync_max_rtt_ms: int
    time_sync_retries: int
    timestamp_safety_ms: int
    cooldown_seconds: int
    trade_qty: float
    cycle_mode: bool
    cycle_target_bps: float
    cycle_max_order_age_sec: int
    entry_bps: float
    exit_bps: float
    use_market_orders_for_cycle: bool
    cancel_all_orders_on_start: bool
    reprice_stale_order: bool
    max_open_position_minutes: int
    max_daily_loss_usdt: float
    max_trades_per_hour: int
    kill_switch: bool
    hold_max_minutes: int
    force_exit_bps: float
    force_exit_reprice_min_sec: int
    force_exit_reprice_dev_bps: float
    profit_floor: bool
    max_open_orders_per_symbol: int
    status_log_interval_sec: int
    cooldown_status_log_interval_sec: int


def _get_bool(value: str, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "y"}


def get_settings() -> Settings:
    return Settings(
        api_key=os.getenv("BINANCE_API_KEY", ""),
        api_secret=os.getenv("BINANCE_API_SECRET", ""),
        testnet=_get_bool(os.getenv("BINANCE_TESTNET"), True),
        symbol=os.getenv("BINANCE_SYMBOL", "BTCUSDT"),
        timeframe=os.getenv("TIMEFRAME", "1m"),
        dry_run=_get_bool(os.getenv("DRY_RUN"), True),
        manual_test_order=_get_bool(os.getenv("MANUAL_TEST_ORDER"), False),
        recv_window_ms=int(os.getenv("BINANCE_RECV_WINDOW_MS", "10000")),
        time_sync_on_start=_get_bool(os.getenv("TIME_SYNC_ON_START"), True),
        time_sync_max_rtt_ms=int(os.getenv("BINANCE_TIME_SYNC_MAX_RTT_MS", "2000")),
        time_sync_retries=int(os.getenv("BINANCE_TIME_SYNC_RETRIES", "3")),
        timestamp_safety_ms=int(os.getenv("BINANCE_TIMESTAMP_SAFETY_MS", "2000")),
        cooldown_seconds=int(os.getenv("COOLDOWN_SECONDS", "60")),
        trade_qty=float(os.getenv("TRADE_QTY", "0.0001")),
        cycle_mode=_get_bool(os.getenv("CYCLE_MODE"), False),
        cycle_target_bps=float(os.getenv("CYCLE_TARGET_BPS", "20")),
        cycle_max_order_age_sec=int(os.getenv("CYCLE_MAX_ORDER_AGE_SEC", "120")),
        entry_bps=float(os.getenv("ENTRY_BPS", "5")),
        exit_bps=float(os.getenv("EXIT_BPS", "5")),
        use_market_orders_for_cycle=_get_bool(os.getenv("USE_MARKET_ORDERS_FOR_CYCLE"), False),
        cancel_all_orders_on_start=_get_bool(os.getenv("CANCEL_ALL_ORDERS_ON_START"), False),
        reprice_stale_order=_get_bool(os.getenv("REPRICE_STALE_ORDER"), True),
        max_open_position_minutes=int(os.getenv("MAX_OPEN_POSITION_MINUTES", "120")),
        max_daily_loss_usdt=float(os.getenv("MAX_DAILY_LOSS_USDT", "10")),
        max_trades_per_hour=int(os.getenv("MAX_TRADES_PER_HOUR", "10")),
        kill_switch=_get_bool(os.getenv("KILL_SWITCH"), False),
        hold_max_minutes=int(os.getenv("HOLD_MAX_MINUTES", "20")),
        force_exit_bps=float(os.getenv("FORCE_EXIT_BPS", "10")),
        force_exit_reprice_min_sec=int(os.getenv("FORCE_EXIT_REPRICE_MIN_SEC", "15")),
        force_exit_reprice_dev_bps=float(os.getenv("FORCE_EXIT_REPRICE_DEV_BPS", "10")),
        profit_floor=_get_bool(os.getenv("PROFIT_FLOOR"), True),
        max_open_orders_per_symbol=int(os.getenv("MAX_OPEN_ORDERS_PER_SYMBOL", "1")),
        status_log_interval_sec=int(
            os.getenv("LOG_STATUS_EVERY_SEC", os.getenv("STATUS_LOG_INTERVAL_SEC", "10"))
        ),
        cooldown_status_log_interval_sec=int(
            os.getenv(
                "LOG_COOLDOWN_EVERY_SEC",
                os.getenv("COOLDOWN_STATUS_LOG_INTERVAL_SEC", "300"),
            )
        ),
    )
